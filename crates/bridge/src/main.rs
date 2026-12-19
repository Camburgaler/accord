//! Bridge: relays telemetry frames from the game (port 5555) to tools (port 5556).

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::Mutex;
use std::thread;

use telemetry::TelemetryV2;

/// The most recent tool connection wins; the GUI reconnects on startup.
static LATEST_TOOL: Mutex<Option<TcpStream>> = Mutex::new(None);

fn main() {
    // The injected DLL connects here.
    let dll_listener = TcpListener::bind(("127.0.0.1", 5555)).expect("bind 5555");

    // Tools (e.g. the map GUI) connect here.
    let tool_listener = TcpListener::bind(("127.0.0.1", 5556)).expect("bind 5556");

    thread::spawn(move || {
        for stream in tool_listener.incoming().flatten() {
            stream.set_nodelay(true).ok();
            *LATEST_TOOL.lock().unwrap() = Some(stream);
            println!("tool connected");
        }
    });

    println!("bridge listening: dll on 5555, tools on 5556");

    for dll in dll_listener.incoming().flatten() {
        dll.set_nodelay(true).ok();
        println!("dll connected");

        let mut buf = [0u8; TelemetryV2::SIZE];
        loop {
            match dll.read_exact(&mut buf) {
                Ok(()) => {
                    // Safe: TelemetryV2 is repr(C) with no padding.
                    let frame =
                        unsafe { std::ptr::read(buf.as_ptr() as *const TelemetryV2) };
                    println!(
                        "t={} {} local=({:.1}, {:.1}, {:.1}) chunk=({:.1}, {:.1}, {:.1}) rot={:.2}",
                        frame.timestamp_ms,
                        frame.block_id_string(),
                        frame.local_x,
                        frame.local_y,
                        frame.local_z,
                        frame.chunk_x,
                        frame.chunk_y,
                        frame.chunk_z,
                        frame.yaw,
                    );
                    if let Some(tool) = LATEST_TOOL.lock().unwrap().as_mut() {
                        let _ = tool.write_all(&buf);
                    }
                }
                Err(e) => {
                    println!("dll disconnected: {e}");
                    break;
                }
            }
        }
    }
}
