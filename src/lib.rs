use eldenring::{
    cs::{CSChrPhysicsModule, CSMenuManImp, CSTaskGroupIndex, CSTaskImp, WorldChrMan},
    fd4::FD4TaskData,
    position::HavokPosition,
    util::system::wait_for_system_init,
};
use fromsoftware_shared::{F32Vector4, FromStatic, OwnedPtr, program::Program, task::*};
use std::{
    fmt::Arguments,
    fs::OpenOptions,
    io::Write,
    net::TcpStream,
    sync::{
        Mutex,
        atomic::{AtomicU64, Ordering},
    },
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use telemetry::{TelemetrySocket, TelemetryV3};

const BUILD_ID: &str = "2.7.2-8f76807d-mapv3";
const ENABLE_TASK_REGISTRATION: bool = true;
const WORLD_MAP_VIEW_MODEL_OFFSET: usize = 0x250;
const MAP_LOCATION_OFFSET: usize = 0x24;
const MASTER_MAP_PX: f32 = 10496.0;

#[repr(C)]
#[derive(Clone, Copy, Debug)]
struct MapLocation {
    map_id: i32,
    x: f32,
    y: f32,
    underground: i32,
    orientation_deg: f32,
}

impl MapLocation {
    fn validated(self) -> Option<Self> {
        if self.map_id != 0 && self.map_id != 10 {
            return None;
        }
        if !self.x.is_finite() || !self.y.is_finite() || !self.orientation_deg.is_finite() {
            return None;
        }
        if !(0.0..=MASTER_MAP_PX).contains(&self.x) || !(0.0..=MASTER_MAP_PX).contains(&self.y) {
            return None;
        }
        if self.x == 0.0 && self.y == 0.0 {
            return None;
        }
        Some(self)
    }
}

static LOG_LOCK: Mutex<()> = Mutex::new(());

/// Read the game's current map-screen location on the game thread.
///
/// # Safety
///
/// The offsets are specific to executable 2.7.2 and the pinned fromsoftware-rs
/// layout. The menu and view-model pointers must remain valid for this read.
unsafe fn read_map_location() -> Option<MapLocation> {
    let menu = unsafe { CSMenuManImp::instance() }.ok()?;
    let popup = menu.popup_menu?;
    let view_model = unsafe {
        popup
            .as_ptr()
            .cast::<u8>()
            .add(WORLD_MAP_VIEW_MODEL_OFFSET)
            .cast::<usize>()
            .read()
    };
    if view_model == 0 {
        return None;
    }
    let location = unsafe {
        (view_model as *const u8)
            .add(MAP_LOCATION_OFFSET)
            .cast::<MapLocation>()
            .read()
    };
    location.validated()
}

// Flush every checkpoint so the final line survives a process abort.
fn log(message: Arguments<'_>) {
    let _guard = match LOG_LOCK.lock() {
        Ok(guard) => guard,
        Err(poisoned) => poisoned.into_inner(),
    };
    let path = std::env::temp_dir().join(format!(
        "accord-crash-{}-{}.log",
        BUILD_ID,
        std::process::id()
    ));
    let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) else {
        return;
    };
    let timestamp_ms = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_millis())
        .unwrap_or(0);
    let _ = writeln!(file, "{timestamp_ms} {message}");
    let _ = file.flush();
}

#[unsafe(no_mangle)]
/// # Safety
///
/// This is exposed this way such that windows LoadLibrary API can call it. Do not call this yourself.
pub unsafe extern "C" fn DllMain(_hmodule: usize, reason: u32) -> bool {
    // Check if the reason for the call is DLL_PROCESS_ATTACH.
    // This indicates that the DLL is being loaded into a process.
    if reason != 1 {
        return true;
    }

    // Kick off new thread.
    std::thread::spawn(|| {
        log(format_args!("startup: worker entered, build={BUILD_ID}"));
        match std::env::current_exe() {
            Ok(path) => log(format_args!("startup: executable={}", path.display())),
            Err(error) => log(format_args!(
                "startup: executable path unavailable: {error}"
            )),
        }
        std::panic::set_hook(Box::new(|info| {
            log(format_args!("panic: {info}"));
        }));
        log(format_args!("startup: callback trace window=1200"));

        // Wait for game (current program we're injected into) to boot up.
        // This will block until the game initializes its systems (singletons, statics, etc).
        log(format_args!("startup: waiting for system init"));
        if let Err(error) = wait_for_system_init(&Program::current(), Duration::MAX) {
            log(format_args!("startup: system init failed: {error}"));
            return;
        }
        log(format_args!("startup: system init complete"));

        // Wait on this worker thread while the main thread initializes the task runner.
        log(format_args!("startup: waiting up to 30s for CSTaskImp"));
        let cs_task = match CSTaskImp::wait_for_instance(Duration::from_secs(30)) {
            Ok(task) => task,
            Err(error) => {
                log(format_args!("startup: CSTaskImp wait failed: {error}"));
                return;
            }
        };
        log(format_args!("startup: CSTaskImp acquired"));

        let last_emit_ms = AtomicU64::new(0);
        let callback_count = AtomicU64::new(0);
        let socket = std::sync::Arc::new(Mutex::new(TelemetrySocket::new()));
        let socket_bg = socket.clone();

        std::thread::spawn(move || {
            log(format_args!("connection: worker entered"));
            loop {
                // Attempt connect WITHOUT holding the lock
                let new_stream = TcpStream::connect("127.0.0.1:5555").ok();

                if let Some(stream) = new_stream {
                    if let Ok(mut sock) = socket_bg.lock() {
                        if sock.stream.is_none() {
                            sock.set_stream(stream);
                            log(format_args!("connection: bridge connected"));
                        }
                    }
                }

                std::thread::sleep(Duration::from_secs(5));
            }
        });

        if !ENABLE_TASK_REGISTRATION {
            log(format_args!(
                "startup: task registration skipped for isolation"
            ));
            return;
        }

        // Register a new task with the game to happen every frame during the gameloops
        // ChrIns_PostPhysics phase because all the physics calculations have ran at this
        // point.
        log(format_args!("startup: registering recurring task"));
        cs_task.run_recurring(
            // The registered task will be our closure.
            move |_: &FD4TaskData| {
                let callback_index = callback_count.fetch_add(1, Ordering::Relaxed);
                let trace = callback_index < 1200 || callback_index % 300 == 0;
                if trace {
                    log(format_args!("callback {callback_index}: entered"));
                }

                let now_ms = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .unwrap()
                    .as_millis() as u64;

                let prev = last_emit_ms.load(Ordering::Relaxed);

                if now_ms - prev >= 100 {
                    last_emit_ms.store(now_ms, Ordering::Relaxed);

                    // Grab the main player from WorldChrMan if it's available. Bail otherwise.
                    if trace {
                        log(format_args!(
                            "callback {callback_index}: reading WorldChrMan"
                        ));
                    }
                    let Some(player) = unsafe { WorldChrMan::instance() }
                        .ok()
                        .and_then(|w| w.main_player.as_ref())
                    else {
                        if trace {
                            log(format_args!("callback {callback_index}: no main player"));
                        }
                        return;
                    };
                    if trace {
                        log(format_args!(
                            "callback {callback_index}: main player acquired"
                        ));
                    }

                    // Grab physics module from player.
                    let physics: &OwnedPtr<CSChrPhysicsModule> = &player.chr_ins.modules.physics;

                    // Send position and direction, plus the pieces needed to
                    // rebuild a stable world position on the other end: the
                    // current map cell and the anchor of its map chunk.
                    if trace {
                        log(format_args!(
                            "callback {callback_index}: reading physics position and orientation"
                        ));
                    }
                    let pos: HavokPosition = physics.position;
                    let yaw: f32 = physics.orientation.to_euler_angles().1; // 0: pitch, 1: yaw, 2: roll
                    if trace {
                        log(format_args!(
                            "callback {callback_index}: reading chunk_position"
                        ));
                    }
                    let chunk: F32Vector4 = player.chr_ins.chunk_position;
                    if trace {
                        log(format_args!(
                            "callback {callback_index}: reading block_origin"
                        ));
                    }
                    let block_origin: i32 = player.chr_ins.block_origin.into();
                    if trace {
                        log(format_args!(
                            "callback {callback_index}: block_origin={block_origin:#x}"
                        ));
                    }

                    let delta_x: f32 = pos.0 - chunk.0;
                    let delta_y: f32 = pos.1 - chunk.1;
                    let delta_z: f32 = pos.2 - chunk.2;

                    let map_location = unsafe { read_map_location() };
                    if trace {
                        match map_location {
                            Some(location) => log(format_args!(
                                "callback {callback_index}: map_id={} map_px=({:.1}, {:.1}) angle={:.1} underground={}",
                                location.map_id,
                                location.x,
                                location.y,
                                location.orientation_deg,
                                location.underground,
                            )),
                            None => log(format_args!(
                                "callback {callback_index}: no valid map location"
                            )),
                        }
                    }

                    let mut frame = TelemetryV3 {
                        timestamp_ms: now_ms,
                        yaw,
                        local_x: delta_x,
                        local_y: delta_y,
                        local_z: delta_z,
                        block_origin,
                        chunk_x: chunk.0,
                        chunk_y: chunk.1,
                        chunk_z: chunk.2,
                        ..Default::default()
                    };
                    if let Some(location) = map_location {
                        frame.map_x = location.x;
                        frame.map_y = location.y;
                        frame.map_angle_deg = location.orientation_deg;
                        frame.map_id = location.map_id;
                        frame.underground = location.underground;
                        frame.map_valid = 1;
                    }

                    let bytes: &[u8] = unsafe {
                        std::slice::from_raw_parts(
                            &frame as *const TelemetryV3 as *const u8,
                            TelemetryV3::SIZE,
                        )
                    };

                    if trace {
                        log(format_args!(
                            "callback {callback_index}: send path starting"
                        ));
                    }
                    if let Ok(mut sock) = socket.lock() {
                        sock.send(bytes);
                    }
                    if trace {
                        log(format_args!(
                            "callback {callback_index}: send path completed"
                        ));
                    }
                }
            },
            // Specify the task group in which physics calculations are already done.
            CSTaskGroupIndex::ChrIns_PostPhysics,
        );
        log(format_args!(
            "startup: recurring task registration returned"
        ));
    });

    // Signal that DllMain executed successfully
    true
}
