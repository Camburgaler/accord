use eframe::{App, Frame, egui};
use egui::{ColorImage, TextureHandle, ViewportBuilder};
use std::{
    collections::HashMap,
    f32::consts::PI,
    io::Read,
    net::TcpListener,
    sync::{Arc, Mutex},
};
use telemetry::TelemetryV3;

// --- The Elden Ring map coordinate system ---------------------------------
//
// The game tracks position in several coordinate spaces (see the position
// module docs in fromsoftware-rs): block-local, global world, havok physics
// and map-screen space. A single raw position is not enough to place the
// player on a map, so the DLL sends every piece needed to rebuild a stable
// world position:
//
//   * the player's current overworld cell (ChrIns::block_origin, m60_xx_yy_zz)
//   * the player's position relative to that cell's chunk anchor
//     (physics position minus ChrIns::chunk_position)
//
// World position and the projection onto the master map image, verified
// against independently reverse-engineered references (1 map pixel equals
// 1 world unit, no rotation):
//
//     world_x  = grid_x * TILE_WORLD + TILE_WORLD / 2 + local_x
//     world_z  = grid_z * TILE_WORLD + TILE_WORLD / 2 + local_z
//     master_x = world_x + MASTER_OFFSET_X
//     master_y = MASTER_OFFSET_Y - world_z
//
// grid_x / grid_z are the second and third digits of the overworld cell id
// (m60_<grid_x>_<grid_z>_..) and the master map image the game's own tiles
// build is MASTER_PX x MASTER_PX pixels. V3 also carries the game's own map
// pixel and layer, which the GUI prefers whenever native artwork is loaded.
const TILE_WORLD: f32 = 256.0;
const MASTER_OFFSET_X: f32 = -7168.0;
const MASTER_OFFSET_Y: f32 = 16640.0;
const MASTER_PX: f32 = 10496.0;
const NATIVE_MASTERS: [&str; 2] = ["M00", "M01"];

// The area digit of overworld cell ids (60: Lands Between, 61: underground).
const AREA_OVERWORLD: u8 = 60;
const AREA_UNDERGROUND: u8 = 61;

type MapTextures = HashMap<&'static str, TextureHandle>;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum PositionSource {
    GameMap,
    WorldFallback,
}

struct GuiApp {
    latest: Arc<Mutex<Option<TelemetryV3>>>,
    maps: MapTextures,
    zoom: f32,
    show_debug: bool,
}

impl App for GuiApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut Frame) {
        if ctx.input(|i| i.key_pressed(egui::Key::D)) {
            self.show_debug = !self.show_debug;
        }

        if self.show_debug {
            egui::TopBottomPanel::top("debug").show(ctx, |ui: &mut egui::Ui| {
                let guard = self.latest.lock().unwrap();
                match guard.as_ref() {
                    Some(frame) => {
                        let (world_x, world_z) = frame_to_world(frame);
                        let world_map_px = world_to_master_px(world_x, world_z);
                        let (selected_px, source) = frame_to_master_px(frame);
                        ui.label(format!(
                            "cell {}  grid ({}, {})  local ({:.1}, {:.1}, {:.1})",
                            frame.block_id_string(),
                            frame.grid_x(),
                            frame.grid_z(),
                            frame.local_x,
                            frame.local_y,
                            frame.local_z,
                        ));
                        ui.label(format!(
                            "chunk ({:.1}, {:.1}, {:.1})  world ({:.1}, {:.1})  world map px ({:.1}, {:.1})  yaw {:.2}",
                            frame.chunk_x,
                            frame.chunk_y,
                            frame.chunk_z,
                            world_x,
                            world_z,
                            world_map_px.x,
                            world_map_px.y,
                            frame.yaw,
                        ));
                        match frame.map_master() {
                            Some(master) => {
                                ui.label(format!(
                                    "game map {master} px ({:.1}, {:.1})  angle {:.1}  underground {}  source {:?}",
                                    frame.map_x,
                                    frame.map_y,
                                    frame.map_angle_deg,
                                    frame.underground,
                                    source,
                                ));
                                if !NATIVE_MASTERS.contains(&master) {
                                    ui.label(format!(
                                        "native {master} artwork is not loaded; world fallback is unverified"
                                    ));
                                }
                            }
                            None => {
                                ui.label("game map px unavailable; using world fallback");
                            }
                        }
                        if source == PositionSource::GameMap {
                            let delta = selected_px - world_map_px;
                            ui.label(format!(
                                "game minus world delta ({:.1}, {:.1})",
                                delta.x, delta.y
                            ));
                        }
                        let (area, _, _, _) = block_origin_parts(frame.block_origin);
                        if source == PositionSource::WorldFallback
                            && area != AREA_OVERWORLD
                            && area != AREA_UNDERGROUND
                        {
                            ui.label(format!(
                                "world fallback is unmapped for area {} (legacy dungeons need game map pixels)",
                                frame.block_id_string()
                            ));
                        }
                    }
                    None => {
                        ui.label("Waiting for telemetry…");
                    }
                }
            });
        }

        egui::CentralPanel::default().show(ctx, |ui: &mut egui::Ui| {
            ui.heading("Elden Ring Telemetry");

            if let Some(frame) = self.latest.lock().unwrap().as_ref() {
                let (player_px, source) = frame_to_master_px(frame);
                let active_master = frame
                    .map_master()
                    .filter(|master| NATIVE_MASTERS.contains(master));
                let source_label = match source {
                    PositionSource::GameMap => "game map pixel",
                    PositionSource::WorldFallback => "world fallback (unverified)",
                };
                ui.label(format!(
                    "Map layer: {}  Position source: {source_label}",
                    active_master.unwrap_or("M00 (fallback artwork)")
                ));

                let panel_rect: egui::Rect = ui.max_rect();
                let screen_center: egui::Pos2 = panel_rect.center();
                let map_draw_pos: egui::Pos2 = screen_center - player_px * self.zoom;
                let map_size: egui::Vec2 = egui::vec2(MASTER_PX, MASTER_PX) * self.zoom;
                let map_texture = self
                    .maps
                    .get(active_master.unwrap_or("M00"))
                    .expect("native map texture missing");

                ui.allocate_ui(ui.available_size(), |ui| {
                    ui.painter().image(
                        map_texture.id(),
                        egui::Rect::from_min_size(map_draw_pos, map_size),
                        egui::Rect::from_min_max(egui::pos2(0.0, 0.0), egui::pos2(1.0, 1.0)),
                        egui::Color32::WHITE,
                    );
                });

                let angle = frame_to_direction(frame);
                let dir: egui::Vec2 = egui::vec2(angle.cos(), angle.sin());

                let size: f32 = 8.0;
                let points: [egui::Pos2; 3] = [
                    screen_center + dir * size,
                    screen_center + egui::vec2(-dir.y, dir.x) * size * 0.6,
                    screen_center + egui::vec2(dir.y, -dir.x) * size * 0.6,
                ];

                ui.painter().add(egui::Shape::convex_polygon(
                    points.to_vec(),
                    egui::Color32::RED,
                    egui::Stroke::NONE,
                ));

                let scroll_y = ctx.input(|i| i.smooth_scroll_delta.y);
                if scroll_y != 0.0 {
                    self.zoom *= 1.0 + scroll_y * 0.001;
                    self.zoom = self.zoom.clamp(0.05, 2.0);
                }
            } else {
                ui.label("Waiting for telemetry…");
            }
        });

        ctx.request_repaint();
    }
}

fn main() -> eframe::Result<()> {
    let latest: Arc<Mutex<Option<TelemetryV3>>> = Arc::new(Mutex::new(None));
    let latest_bg: Arc<Mutex<Option<TelemetryV3>>> = latest.clone();

    std::thread::spawn(move || {
        let listener: TcpListener =
            TcpListener::bind("127.0.0.1:5556").expect("Failed to bind GUI listener");
        println!("Telemetry GUI listening on 127.0.0.1:5556");

        let (mut stream, addr) = listener.accept().expect("Failed to accept connection");
        println!("Bridge connected from {:?}", addr);

        let mut buf: [u8; TelemetryV3::SIZE] = [0u8; TelemetryV3::SIZE];

        loop {
            if stream.read_exact(&mut buf).is_err() {
                break;
            }

            let frame: TelemetryV3 =
                unsafe { std::ptr::read_unaligned(buf.as_ptr() as *const TelemetryV3) };
            if !frame.has_valid_header() {
                eprintln!(
                    "Invalid telemetry header: magic={:#x} version={}",
                    frame.magic, frame.version
                );
                break;
            }

            *latest_bg.lock().unwrap() = Some(frame);
        }
    });

    let options: eframe::NativeOptions = eframe::NativeOptions {
        viewport: ViewportBuilder {
            title: Some("Accord - Elden Ring Telemetry".to_owned()),
            inner_size: Some(egui::vec2(800.0, 600.0)),
            ..Default::default()
        },
        ..Default::default()
    };

    eframe::run_native(
        "Accord - Elden Ring Telemetry",
        options,
        Box::new(|_cc: &eframe::CreationContext<'_>| {
            let maps = load_maps(&_cc.egui_ctx);
            Ok(Box::new(GuiApp {
                latest,
                maps,
                zoom: 1.0,
                show_debug: false,
            }))
        }),
    )
}

fn load_maps(ctx: &egui::Context) -> MapTextures {
    NATIVE_MASTERS
        .into_iter()
        .map(|master| (master, load_map(ctx, master)))
        .collect()
}

/// Load one stitched native master generated from the local game install.
fn load_map(ctx: &egui::Context, master: &'static str) -> TextureHandle {
    let filename = format!("master_{master}.png");
    let mut candidates: Vec<std::path::PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join(&filename));
            candidates.push(dir.join("../../.map-assets/cache").join(&filename));
        }
    }
    candidates.push(
        std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../.map-assets/cache")
            .join(&filename),
    );

    let path = candidates
        .iter()
        .find(|path| path.is_file())
        .unwrap_or_else(|| {
            panic!("could not find native {master} master; looked in {candidates:?}")
        });
    let image = image::open(path)
        .unwrap_or_else(|error| panic!("failed to load {}: {error}", path.display()))
        .to_rgba8();
    assert_eq!(
        (image.width(), image.height()),
        (MASTER_PX as u32, MASTER_PX as u32),
        "native {master} master has unexpected dimensions"
    );

    let size: [usize; 2] = [image.width() as usize, image.height() as usize];
    let pixels = image.into_raw();
    let color_image = ColorImage::from_rgba_unmultiplied(size, &pixels);

    ctx.load_texture(master, color_image, egui::TextureOptions::LINEAR)
}

/// Unpack the packed BlockId into (area, grid_x, grid_z, index).
fn block_origin_parts(block_origin: i32) -> (u8, u8, u8, u8) {
    (
        ((block_origin >> 24) & 0xFF) as u8,
        ((block_origin >> 16) & 0xFF) as u8,
        ((block_origin >> 8) & 0xFF) as u8,
        (block_origin & 0xFF) as u8,
    )
}

/// Rebuild the global world position from a telemetry frame.
fn frame_to_world(frame: &TelemetryV3) -> (f32, f32) {
    let (_, grid_x, grid_z, _) = block_origin_parts(frame.block_origin);
    (
        grid_x as f32 * TILE_WORLD + TILE_WORLD / 2.0 + frame.local_x,
        grid_z as f32 * TILE_WORLD + TILE_WORLD / 2.0 + frame.local_z,
    )
}

/// Project a world position onto the native master map, in master pixels.
fn world_to_master_px(world_x: f32, world_z: f32) -> egui::Vec2 {
    egui::vec2(world_x + MASTER_OFFSET_X, MASTER_OFFSET_Y - world_z)
}

fn has_native_game_map(frame: &TelemetryV3) -> bool {
    frame
        .map_master()
        .is_some_and(|master| NATIVE_MASTERS.contains(&master))
}

fn frame_to_master_px(frame: &TelemetryV3) -> (egui::Vec2, PositionSource) {
    if has_native_game_map(frame) {
        return (
            egui::vec2(frame.map_x, frame.map_y),
            PositionSource::GameMap,
        );
    }
    let (world_x, world_z) = frame_to_world(frame);
    (
        world_to_master_px(world_x, world_z),
        PositionSource::WorldFallback,
    )
}

fn frame_to_direction(frame: &TelemetryV3) -> f32 {
    if has_native_game_map(frame) {
        (frame.map_angle_deg - 90.0).to_radians()
    } else {
        frame.yaw + PI / 2.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reference_example_projects_to_master_pixels() {
        // EldenRingMap tools/live_memory.py documents this example as
        // px=3699.2, py=7350.1 in the 10496-square master space.
        let map_px = world_to_master_px(10867.2, 9289.9);
        assert!((map_px.x - 3699.2).abs() < 0.001);
        assert!((map_px.y - 7350.1).abs() < 0.001);
    }

    #[test]
    fn block_origin_digits_match_the_map_cell_name() {
        let block_origin = (60 << 24) | (51 << 16) | (45 << 8);
        assert_eq!(block_origin_parts(block_origin), (60, 51, 45, 0));
    }

    #[test]
    fn loaded_game_map_pixels_are_preferred() {
        for (map_id, underground, master) in [(0, 0, "M00"), (0, 1, "M01")] {
            let mut frame = TelemetryV3::default();
            frame.map_valid = 1;
            frame.map_id = map_id;
            frame.underground = underground;
            frame.map_x = 3699.2;
            frame.map_y = 7350.1;
            frame.map_angle_deg = 142.0;

            assert_eq!(frame.map_master(), Some(master));
            let (map_px, source) = frame_to_master_px(&frame);
            assert_eq!(source, PositionSource::GameMap);
            assert_eq!(map_px, egui::vec2(3699.2, 7350.1));
            assert_eq!(frame_to_direction(&frame), 52.0f32.to_radians());
        }
    }

    #[test]
    fn world_fallback_is_used_without_a_valid_loaded_pixel() {
        let mut frame = TelemetryV3::default();
        frame.block_origin = (60 << 24) | (51 << 16) | (45 << 8);

        let (map_px, source) = frame_to_master_px(&frame);
        assert_eq!(source, PositionSource::WorldFallback);
        assert_eq!(map_px, egui::vec2(6016.0, 4992.0));

        frame.map_valid = 1;
        frame.map_id = 10;
        frame.map_x = 100.0;
        frame.map_y = 100.0;
        assert_eq!(frame.map_master(), Some("M10"));
        assert_eq!(frame_to_master_px(&frame).1, PositionSource::WorldFallback);
    }
}
