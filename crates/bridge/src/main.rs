//! Bridge: relays telemetry frames from the game (port 5555) to tools (port 5556).

use std::io::{ErrorKind, Write};
use std::net::{TcpListener, TcpStream};
use std::thread;
use std::time::Duration;

use telemetry::TelemetryV2;

fn main() {
    // The injected DLL connects here.
    let dll_listener = TcpListener::bind(("127.0.0.1", 5555)).expect("bind 5555");

    // Tools (e.g. the map GUI) connect here.
    let tool_listener = TcpListener::bind(("127.0.0.1", 5556)).expect("bind 5556");

    // Accept tool connections in the background; the latest one wins.
    let mut tool_stream: Option<TcpStream> = None;
    {
        let listener = tool_listener;
        thread::spawn(move || {
            for stream in listener.incoming() {
                match stream {
                    Ok(stream) => {
                        stream.set_nodelay(true).ok();
                        *LATEST_TOOL.lock().unwrap() = Some(stream);
                    }
                    Err(_) => continue,
                }
            }
        });
    }

    for dll in dll_listener.incoming() {
        let mut dll = match dll {
            Ok(dll) => dll,
            Err(_) => continue,
        };
        dll.set_nodelay(true).ok();
        println!("dll connected");

        loop {
            match dll.read_exact(&mut [0u8; TelemetryV2::SIZE]) {
                Ok(()) => {
                    // Decode the fixed-size frame for logging.
                    let mut bytes = [0u8; TelemetryV2::SIZE];
                    dll.peek(&mut bytes).ok();
                    if let Some(frame) = decode(&bytes) {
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
                    }
                }
                Err(ref e) if e.kind() == ErrorKind::WouldBlock || e.kind() == ErrorKind::TimedOut => {
                    thread::sleep(Duration::from_millis(1));
                    continue;
                }
                Err(_) => {
                    println!("dll disconnected");
                    break;
                }
            }
        }
    }
}

fn decode(bytes: &[u8; TelemetryV2::SIZE]) -> Option<TelemetryV2> {
    Some(unsafe { std::ptr::read(bytes.as_ptr() as *const TelemetryV2) })
}

static LATEST_TOOL: std::sync::Mutex<Option<TcpStream>> = std::sync::Mutex::new(None);
