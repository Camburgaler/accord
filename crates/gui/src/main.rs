//! Map GUI: renders the player position on the Elden Ring overworld map.

use eframe::{App, Frame};
use egui::{ColorImage, TextureHandle};
use std::f32::consts::PI;
use std::io::Read;
use std::net::TcpListener;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::thread;

use telemetry::TelemetryV2;

/// Dimensions of the bundled map image, in pixels.
const MAP_WIDTH_PX: f32 = 7588.0;
const MAP_HEIGHT_PX: f32 = 7140.0;

// --- The Elden Ring map coordinate system ---------------------------------
//
// The game tracks position in several coordinate spaces (see the position
// module docs in fromsoftware-rs): block-local, global world, havok physics
// and map-screen space. The DLL sends the pieces needed to rebuild a stable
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
//   world_x  = grid_x * TILE_WORLD + TILE_WORLD / 2 + local_x
//   world_z  = grid_z * TILE_WORLD + TILE_WORLD / 2 + local_z
//   master_x = world_x + MASTER_OFFSET_X
//   master_y = MASTER_OFFSET_Y - world_z
//
// grid_x / grid_z are the second and third digits of the overworld cell id
// (m60_<grid_x>_<grid_z>_..) and the master map image the game's own tiles
// build is MASTER_PX x MASTER_PX pixels.
const TILE_WORLD: f32 = 256.0;
const MASTER_OFFSET_X: f32 = -7168.0;
const MASTER_OFFSET_Y: f32 = 16640.0;
const MASTER_PX: f32 = 10496.0;

// Calibration of the bundled map image against the master image. If the image
// spans the whole master map these defaults are exact; otherwise stand at a
// known landmark, open the debug overlay (D) and tune.
const IMG_SCALE_X: f32 = MAP_WIDTH_PX / MASTER_PX;
const IMG_SCALE_Y: f32 = MAP_HEIGHT_PX / MASTER_PX;
const IMG_ORIGIN_X: f32 = 0.0;
const IMG_ORIGIN_Y: f32 = 0.0;

/// The area digit of the map cell id (60: Lands Between overworld, 61: underground).
const AREA_OVERWORLD: u8 = 60;
const AREA_UNDERGROUND: u8 = 61;

struct GuiApp {
    latest: Arc<Mutex<Option<TelemetryV2>>>,
    map: TextureHandle,
    zoom: f32,
    show_debug: bool,
}

impl App for GuiApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut Frame) {
        if ctx.input(|i| i.key_pressed(egui::Key::D)) {
            self.show_debug = !self.show_debug;
        }

        if self.show_debug {
            egui::TopBottomPanel::top("debug").show(ctx, |ui| {
                let guard = self.latest.lock().unwrap();
                match guard.as_ref() {
                    Some(frame) => {
                        let (world_x, world_z) = frame_to_world(frame);
                        let img = world_to_image_px(world_x, world_z);
                        let (area, _, _, _) = block_origin_parts(frame.block_origin);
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
                            "chunk ({:.1}, {:.1}, {:.1})  world ({:.1}, {:.1})  image px ({:.0}, {:.0})  yaw {:.2}",
                            frame.chunk_x,
                            frame.chunk_y,
                            frame.chunk_z,
                            world_x,
                            world_z,
                            img.x,
                            img.y,
                            frame.yaw,
                        ));
                        if area != AREA_OVERWORLD && area != AREA_UNDERGROUND {
                            ui.label(format!(
                                "unmapped area {} (legacy dungeons use their own local frame)",
                                frame.block_id_string()
                            ));
                        }
                    }
                    None => ui.label("waiting for telemetry..."),
                }
            });
        }

        egui::CentralPanel::default().show(ctx, |ui| {
            ui.heading("Elden Ring Telemetry");

            if let Some(frame) = self.latest.lock().unwrap().as_ref() {
                let map_size = egui::vec2(
                    MAP_WIDTH_PX * self.zoom,
                    MAP_HEIGHT_PX * self.zoom,
                );

                let (response, painter) =
                    ui.allocate_painter(map_size, egui::Sense::click_and_drag());
                let to_screen = egui::emath::RectTransform::from_to(
                    egui::Rect::from_min_size(egui::Pos2::ZERO, map_size),
                    response.rect,
                );

                painter.rect_filled(response.rect, 0.0, egui::Color32::BLACK);

                let map_rect = to_screen.transform_rect(egui::Rect::from_min_size(
                    egui::Pos2::ZERO,
                    map_size,
                ));
                painter.image(self.map.id(), map_rect, egui::Color32::WHITE);

                let (world_x, world_z) = frame_to_world(frame);
                let pos = to_screen * world_to_image_px(world_x, world_z);

                // The game's yaw of 0 points south on the map image, hence
                // the PI / 2 offset when converting to a screen direction.
                let yaw: f32 = frame.yaw + PI / 2.0;

                let dir = egui::vec2(yaw.cos(), yaw.sin());
                let tip = pos + dir * 16.0;
                let left = pos + egui::vec2(
                    (yaw + 2.6).cos(),
                    (yaw + 2.6).sin(),
                ) * -10.0;
                let right = pos + egui::vec2(
                    (yaw - 2.6).cos(),
                    (yaw - 2.6).sin(),
                ) * -10.0;

                painter.add(egui::Shape::convex_polygon(
                    vec![tip, left, right],
                    egui::Color32::RED,
                    egui::Stroke::new(1.0, egui::Color32::BLACK),
                ));
            } else {
                ui.label("Waiting for telemetry...");
            }
        });

        ctx.request_repaint();
    }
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
fn frame_to_world(frame: &TelemetryV2) -> (f32, f32) {
    let (_, grid_x, grid_z, _) = block_origin_parts(frame.block_origin);
    (
        grid_x as f32 * TILE_WORLD + TILE_WORLD / 2.0 + frame.local_x,
        grid_z as f32 * TILE_WORLD + TILE_WORLD / 2.0 + frame.local_z,
    )
}

/// Project a world position onto the bundled map image, in image pixels.
fn world_to_image_px(world_x: f32, world_z: f32) -> egui::Vec2 {
    let master_x = world_x + MASTER_OFFSET_X;
    let master_y = MASTER_OFFSET_Y - world_z;
    egui::vec2(
        IMG_ORIGIN_X + master_x * IMG_SCALE_X,
        IMG_ORIGIN_Y + master_y * IMG_SCALE_Y,
    )
}

fn load_map(ctx: &egui::Context) -> TextureHandle {
    // Resolve the map image relative to the executable, falling back to the
    // workspace location so cargo run works during development.
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("tlb_overworld_map_half.jpg"));
            candidates.push(dir.join("src/assets/tlb_overworld_map_half.jpg"));
        }
    }
    candidates.push(
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("src/assets/tlb_overworld_map_half.jpg"),
    );

    let path = candidates.iter().find(|p| p.exists()).expect(
        "could not find tlb_overworld_map_half.jpg (looked next to the executable and in crates/gui/src/assets)",
    );

    let image = image::open(path).expect("map image").to_rgba8();
    let (width, height) = image.dimensions();

    let color_image = ColorImage::from_rgba_unmultiplied(
        [width as usize, height as usize],
        &image,
    );

    ctx.load_texture("map", color_image, egui::TextureOptions::default())
}

fn main() {
    let latest: Arc<Mutex<Option<TelemetryV2>>> = Arc::new(Mutex::new(None));

    // Listen for telemetry frames from the bridge in the background.
    let listener = TcpListener::bind(("127.0.0.1", 5556)).expect("bind 5556");
    {
        let latest = latest.clone();
        thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let mut reader = stream;
                let mut buf = [0u8; TelemetryV2::SIZE];
                loop {
                    if reader.read_exact(&mut buf).is_err() {
                        break;
                    }
                    // Safe: TelemetryV2 is repr(C) with no padding.
                    let frame =
                        unsafe { std::ptr::read(buf.as_ptr() as *const TelemetryV2) };
                    *latest.lock().unwrap() = Some(frame);
                }
            }
        });
    }

    let native_options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([1024.0, 900.0])
            .with_title("Accord"),
        ..Default::default()
    };

    eframe::run_native(
        "Accord",
        native_options,
        Box::new(|cc| {
            let map = load_map(&cc.egui_ctx);
            let app = GuiApp {
                latest,
                map,
                zoom: 0.4,
                show_debug: false,
            };
            Box::new(app)
        }),
    )
    .expect("run gui");
}
