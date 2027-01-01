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

pub const TELEMETRY_MAGIC: u32 = u32::from_le_bytes(*b"ACD2");
pub const TELEMETRY_VERSION: u32 = 2;

/// Telemetry frame, version 2.
///
/// Carries both the pieces needed to rebuild a stable world position and the
/// game's own map-screen position: the player's current map cell, position
/// relative to the chunk anchor, the anchor itself, and native map pixel,
/// angle, family, and underground state. `map_valid` is 1 only when the map
/// structure passed sanity checks.
///
/// The world position is reconstructed as (see the coordinate system docs in
/// the README):
///
/// ```text
/// world_x = grid_x * 256 + 128 + local_x
/// world_z = grid_z * 256 + 128 + local_z
/// ```
///
/// where grid_x and grid_z are the second and third digits of the overworld
/// cell id (m60_grid_x_grid_z_index). The GUI prefers native map pixels for
/// M00/M01 and uses the world projection as a fallback and debug cross-check.
#[repr(C)]
#[derive(Debug, Copy, Clone)]
pub struct TelemetryV2 {
    pub magic: u32,
    pub version: u32,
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
    // Native map-screen position in the 10496-square master-pixel space.
    pub map_x: f32,
    pub map_y: f32,
    pub map_angle_deg: f32,
    pub map_id: i32,
    pub underground: i32,
    pub map_valid: u32,
}

impl TelemetryV2 {
    pub const SIZE: usize = std::mem::size_of::<TelemetryV2>();

    pub fn has_valid_header(&self) -> bool {
        self.magic == TELEMETRY_MAGIC && self.version == TELEMETRY_VERSION
    }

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

    pub fn map_master(&self) -> Option<&'static str> {
        if self.map_valid != 1 {
            return None;
        }
        match (self.map_id, self.underground & 1) {
            (0, 0) => Some("M00"),
            (0, 1) => Some("M01"),
            (10, 0) => Some("M10"),
            (10, 1) => Some("M11"),
            _ => None,
        }
    }
}

impl Default for TelemetryV2 {
    fn default() -> Self {
        Self {
            magic: TELEMETRY_MAGIC,
            version: TELEMETRY_VERSION,
            timestamp_ms: 0,
            yaw: 0.0,
            local_x: 0.0,
            local_y: 0.0,
            local_z: 0.0,
            block_origin: 0,
            chunk_x: 0.0,
            chunk_y: 0.0,
            chunk_z: 0.0,
            map_x: 0.0,
            map_y: 0.0,
            map_angle_deg: 0.0,
            map_id: -1,
            underground: 0,
            map_valid: 0,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn v2_layout_and_header_are_stable() {
        assert_eq!(TelemetryV1::SIZE, 24);
        assert_eq!(TelemetryV2::SIZE, 72);
        assert_eq!(TELEMETRY_MAGIC, u32::from_le_bytes(*b"ACD2"));
        assert_eq!(TELEMETRY_VERSION, 2);

        let frame = TelemetryV2::default();
        assert!(frame.has_valid_header());
        assert_eq!(frame.magic, u32::from_le_bytes(*b"ACD2"));
        assert_eq!(frame.version, 2);
    }

    #[test]
    fn map_master_uses_map_id_and_underground_flag() {
        let mut frame = TelemetryV2::default();
        assert_eq!(frame.map_master(), None);

        frame.map_valid = 1;
        frame.map_id = 0;
        assert_eq!(frame.map_master(), Some("M00"));
        frame.underground = 1;
        assert_eq!(frame.map_master(), Some("M01"));
        frame.map_id = 10;
        assert_eq!(frame.map_master(), Some("M11"));
        frame.underground = 0;
        assert_eq!(frame.map_master(), Some("M10"));
    }
}
