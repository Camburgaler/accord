//! Telemetry types shared between the injected DLL, the bridge and the GUI.

use std::io::{Read, Write};
use std::net::TcpStream;

/// Telemetry frame, version 1.
///
/// Sends the yaw plus the position of the player relative to the current map
/// chunk anchor (physics position minus `ChrIns::chunk_position`). Retained
/// for compatibility with the original release.
#[repr(C)]
#[derive(Debug, Copy, Clone)]
pub struct TelemetryV1 {
    pub timestamp_ms: u64,
    pub yaw: f32,
    pub x: f32,
    pub y: f32,
    pub z: f32,
}

impl TelemetryV1 {
    pub const SIZE: usize = std::mem::size_of::<TelemetryV1>();
}

/// Telemetry frame, version 2.
///
/// Sends everything needed to rebuild a stable world position on the other
/// side of the wire: the player's current map cell, their position relative
/// to that cell's chunk anchor, and the anchor itself.
///
/// The world position is reconstructed as (see the coordinate system docs in
/// the repository README):
///
/// ```text
/// world_x = grid_x * 256 + 128 + local_x
/// world_z = grid_z * 256 + 128 + local_z
/// ```
///
/// where `grid_x` and `grid_z` are the second and third digits of the
/// overworld cell id (m60_grid_x_grid_z_index).
#[repr(C)]
#[derive(Debug, Copy, Clone)]
pub struct TelemetryV2 {
    pub timestamp_ms: u64,
    /// Direction the player is facing, in radians.
    pub yaw: f32,
    /// Position relative to the current map chunk anchor, i.e. physics
    /// position minus `ChrIns::chunk_position`. These are the values
    /// TelemetryV1 sent as x/y/z.
    pub local_x: f32,
    pub local_y: f32,
    pub local_z: f32,
    /// `ChrIns::block_origin` packed the way the game packs a
    /// [`BlockId`](fromsoftware_rs::prelude::BlockId):
    /// area << 24 | block << 16 | region << 8 | index.
    /// For overworld cells (m60_xx_yy_zz) the block digit is the map grid x
    /// and the region digit is the map grid z.
    pub block_origin: i32,
    /// `ChrIns::chunk_position`: the anchor of the current map chunk in
    /// global map chunk coordinates.
    pub chunk_x: f32,
    pub chunk_y: f32,
    pub chunk_z: f32,
}

impl TelemetryV2 {
    pub const SIZE: usize = std::mem::size_of::<TelemetryV2>();

    /// The area digit of the map cell id (60 for the Lands Between overworld).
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

/// Sends telemetry frames from inside the game process to the local bridge.
pub struct TelemetrySocket {
    stream: Option<TcpStream>,
    port: u16,
}

impl TelemetrySocket {
    /// Create a socket that lazily connects to localhost on the given port.
    pub fn new(port: u16) -> Self {
        TelemetrySocket { stream: None, port }
    }

    /// Send one frame; attempts a reconnect if the connection is down.
    pub fn send(&mut self, frame: &[u8]) {
        if self.stream.is_none() {
            self.stream = TcpStream::connect(("127.0.0.1", self.port)).ok();
        }
        if let Some(stream) = self.stream.as_mut() {
            let _ = stream.write_all(frame);
        }
    }

    /// Read one frame; returns None if no complete frame is available yet.
    pub fn read(&mut self, size: usize) -> Option<Vec<u8>> {
        let stream = self.stream.as_mut()?;
        let mut buf = vec![0u8; size];
        stream.read_exact(&mut buf).ok()?;
        Some(buf)
    }
}
