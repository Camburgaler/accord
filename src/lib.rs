//! Injected DLL: reads live player state from the running game and sends it
//! to the local telemetry bridge.

#![feature(once_wait)]

use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use fromsoftware_rs::prelude::*;
use fromsoftware_rs::x64::HookFlag;
use telemetry::{TelemetrySocket, TelemetryV2};

#[fromsoftware_rs::hook(CSFKickRequest, flags = "NoFlags")]
fn kick_request(req: &CSFKickRequest) {
    println!("[accord] kick request {:?}", req.message);
    original!(req);
}

unsafe fn poll() {
    // Poll the global game world.
    let ptr: OwnedPtr<GameWorld> = OwnedPtr::new(0x7FF70FC3FFF0);

    let world: &GameWorld = ptr.as_ref();

    let Some(field_area) = world.get_field_area() else {
        return;
    };

    let Some(player) = field_area.get_main_player() else {
        return;
    };

    let Ok(physics) = player.physics.read() else {
        return;
    };

    let Some(player) = player.chr_ins.player() else {
        return;
    };

    // Send position and direction, plus the pieces needed to rebuild a stable
    // world position on the other end: the current map cell and the anchor of
    // its map chunk.
    let pos: HavokPosition = physics.position;
    let yaw: f32 = physics.orientation.to_euler_angles().1; // 0: pitch, 1: yaw, 2: roll
    let chunk: F32Vector4 = player.chr_ins.chunk_position;
    let block_origin: i32 = player.chr_ins.block_origin.into();

    let frame = TelemetryV2 {
        timestamp_ms: SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_millis() as u64,
        yaw: yaw,
        local_x: pos.0 - chunk.0,
        local_y: pos.1 - chunk.1,
        local_z: pos.2 - chunk.2,
        block_origin: block_origin,
        chunk_x: chunk.0,
        chunk_y: chunk.1,
        chunk_z: chunk.2,
    };

    let mut sock = TelemetrySocket::new(5555);
    sock.send(unsafe {
        std::slice::from_raw_parts(
            (&frame as *const TelemetryV2) as *const u8,
            TelemetryV2::SIZE,
        )
    });
}

#[fromsoftware_rs::entry]
fn attach() {
    println!("[accord] attached, polling player position");

    // Forward game prints to a log file next to the game executable.
    let log = std::fs::File::create("accord.log").ok();
    if let Some(log) = log {
        fromsoftware_rs::hook_stdout(Some(log));
    }

    // Start a polling loop for the main player.
    thread::spawn(move || loop {
        unsafe { poll() };
        thread::sleep(Duration::from_millis(10));
    });
}

#[fromsoftware_rs::detach]
fn detach() {
    println!("[accord] detached");
}
