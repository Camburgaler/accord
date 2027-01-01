use std::{
    io::{Error, ErrorKind, Read},
    net::{TcpListener, TcpStream},
    sync::Mutex,
    time::{Duration, Instant},
};
use telemetry::{TelemetrySocket, TelemetryV2};

fn main() -> std::io::Result<()> {
    let listener = TcpListener::bind("127.0.0.1:5555")?;
    println!("Telemetry bridge listening on 127.0.0.1:5555");

    let (mut lstream, addr) = listener.accept()?;
    println!("Client connected from {:?}", addr);

    let socket = std::sync::Arc::new(Mutex::new(TelemetrySocket::new()));
    let socket_bg = socket.clone();

    std::thread::spawn(move || {
        loop {
            // Attempt connect WITHOUT holding the lock
            let new_stream = TcpStream::connect("127.0.0.1:5556").ok();

            if let Some(stream) = new_stream {
                let mut sock = socket_bg.lock().unwrap();
                if sock.stream.is_none() {
                    sock.set_stream(stream);
                }
            }

            std::thread::sleep(Duration::from_secs(5));
        }
    });

    let mut buf = [0u8; TelemetryV2::SIZE];
    let mut last_print: Option<Instant> = None;
    let mut last_print_key: Option<(i32, Option<&'static str>)> = None;

    loop {
        lstream.read_exact(&mut buf)?;

        let frame: TelemetryV2 =
            unsafe { std::ptr::read_unaligned(buf.as_ptr() as *const TelemetryV2) };
        if !frame.has_valid_header() {
            return Err(Error::new(
                ErrorKind::InvalidData,
                format!(
                    "invalid telemetry header: magic={:#x} version={}",
                    frame.magic, frame.version
                ),
            ));
        }

        // Print at 1 Hz, but immediately when the cell or map layer changes.
        // Every frame still forwards to the GUI below.
        let print_key = (frame.block_origin, frame.map_master());
        let key_changed = last_print_key != Some(print_key);
        let interval_elapsed = last_print
            .as_ref()
            .map(|instant| instant.elapsed() >= Duration::from_secs(1))
            .unwrap_or(true);
        if key_changed || interval_elapsed {
            let map_status = match frame.map_master() {
                Some(master) => format!(
                    "map={master} px=({:.1}, {:.1}) angle={:.1} underground={}",
                    frame.map_x,
                    frame.map_y,
                    frame.map_angle_deg,
                    frame.underground & 1
                ),
                None => "map=world-fallback".to_owned(),
            };
            println!(
                "t={} {} local=({:.2}, {:.2}, {:.2}) chunk=({:.2}, {:.2}, {:.2}) rot={:.2} {}",
                frame.timestamp_ms,
                frame.block_id_string(),
                frame.local_x,
                frame.local_y,
                frame.local_z,
                frame.chunk_x,
                frame.chunk_y,
                frame.chunk_z,
                frame.yaw,
                map_status,
            );
            last_print = Some(Instant::now());
            last_print_key = Some(print_key);
        }

        let bytes = unsafe {
            std::slice::from_raw_parts(&frame as *const TelemetryV2 as *const u8, TelemetryV2::SIZE)
        };

        if let Ok(mut sock) = socket.lock() {
            sock.send(bytes);
        }
    }
}
