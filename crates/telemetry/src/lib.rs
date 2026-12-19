use std::io::Write;
use std::net::TcpStream;

pub struct TelemetrySocket {
    pub stream: Option<TcpStream>,
}

impl TelemetrySocket {
    pub fn new() -> Self {
        Self { stream: None }
    }

    pub fn set_stream(&mut self, stream: TcpStream) {
        let _ = stream.set_nonblocking(true);
        let _ = stream.set_nodelay(true);
        self.stream = Some(stream);
    }

    pub fn clear(&mut self) {
        self.stream = None;
    }

    pub fn send(&mut self, bytes: &[u8]) {
        let Some(stream) = self.stream.as_mut() else {
            return;
        };

        match stream.write(bytes) {
            Ok(_) => {}
            Err(ref e) if e.kind() == std::io::ErrorKind::WouldBlock => {}
            Err(_) => {
                self.stream = None;
            }
        }
    }
}

#[repr(C)]
#[derive(Debug, Copy, Clone)]
pub struct TelemetryV1 {
    pub timestamp_ms: u64,
    pub yaw: f32, // direction the player is facing in radians
    pub x: f32,   // horizontal map space
    pub y: f32,   // vertical 3D space
    pub z: f32,   // vertical map space
}

impl TelemetryV1 {
    pub const SIZE: usize = std::mem::size_of::<TelemetryV1>();
}

/// Telemetry frame, version 2.
///
/// Sends everything needed to rebuild a stable world position on the other
/// side of the wire: the player's current map cell, their position relative
/// to that cell's chunk anchor, and the anchor itself. The world position is
/// reconstructed as (see the coordinate system docs in the README):
///
/// ```text
/// world_x = grid_x * 256 + 128 + local_x
/// world_z = grid_z * 256 + 128 + local_z
/// ```
///
/// where grid_x and grid_z are the second and third digits of the overworld
/// cell id (m60_grid_x_grid_z_index).
#[repr(C)]
#[derive(Debug, Copy, Clone)]
pub struct TelemetryV2 {
    pub timestamp_ms: u64,
    pub yaw: f32, // direction the player is facing in radians
    // Position relative to the current map chunk anchor, i.e. physics
    // position minus ChrIns::chunk_position. These are the values
    // TelemetryV1 sent as x/y/z.
    pub local_x: f32,
    pub local_y: f32,
    pub local_z: f32,
    // ChrIns::block_origin packed the way the game packs a BlockId:
    // area << 24 | block << 16 | region << 8 | index. For overworld cells
    // (m60_xx_yy_zz) the block digit is the map grid x and the region digit
    // is the map grid z.
    pub block_origin: i32,
    // ChrIns::chunk_position: the anchor of the current map chunk in global
    // map chunk coordinates.
    pub chunk_x: f32,
    pub chunk_y: f32,
    pub chunk_z: f32,
}

impl TelemetryV2 {
    pub const SIZE: usize = std::mem::size_of::<TelemetryV2>();

    /// The area digit of the map cell id (60: Lands Between overworld).
    pub fn area(&self) -> u8 {
        ((self.block_origin >> 24) & 0xFF) as u8
    }

    /// The map grid x digit of an overworld cell id (m60_xx_yy_zz).
    pub fn grid_x(&self) -> u8 {
        ((self.block_origin >> 16) & 0xFF) as u8
    }

    /// The map grid z digit of an overworld cell id (m60_xx_yy_zz).
    pub fn grid_z(&self) -> u8 {
        ((self.block_origin >> 8) & 0xFF) as u8
    }

    /// The full map cell id as a human readable string, e.g. "m60_51_45_00".
    pub fn block_id_string(&self) -> String {
        format!(
            "m{:02}_{:02}_{:02}_{:02}",
            self.area(),
            self.grid_x(),
            self.grid_z(),
            self.block_origin & 0xFF
        )
    }
}
