use eframe::{App, Frame, egui};
use egui::{ColorImage, TextureHandle, ViewportBuilder};
use std::{
    f32::consts::PI,
    io::Read,
    net::TcpListener,
    sync::{Arc, Mutex},
};
use telemetry::TelemetryV2;

const MAP_WIDTH_PX: f32 = 7588.0;
const MAP_HEIGHT_PX: f32 = 7140.0;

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

// The area digit of overworld cell ids (60: Lands Between, 61: underground).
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
            egui::TopBottomPanel::top("debug").show(ctx, |ui: &mut egui::Ui| {
                let guard = self.latest.lock().unwrap();
                match guard.as_ref() {
                    Some(frame) => {
                        let (world_x, world_z) = frame_to_world(frame);
                        let img: egui::Vec2 = world_to_map_px(world_x, world_z);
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
                        let (area, _, _, _) = block_origin_parts(frame.block_origin);
                        if area != AREA_OVERWORLD && area != AREA_UNDERGROUND {
                            ui.label(format!(
                                "unmapped area {} (legacy dungeons use their own local frame)",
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
                let panel_rect: egui::Rect = ui.max_rect();
                let screen_center: egui::Pos2 = panel_rect.center();
                let (world_x, world_z) = frame_to_world(frame);
                let player_px = world_to_map_px(world_x, world_z);
                let map_draw_pos: egui::Pos2 = screen_center - player_px * self.zoom;
                let map_size: egui::Vec2 =
                    egui::vec2(MAP_WIDTH_PX * self.zoom, MAP_HEIGHT_PX * self.zoom);

                ui.allocate_ui(ui.available_size(), |ui| {
                    ui.painter().image(
                        self.map.id(),
                        egui::Rect::from_min_size(map_draw_pos, map_size),
                        egui::Rect::from_min_max(egui::pos2(0.0, 0.0), egui::pos2(1.0, 1.0)),
                        egui::Color32::WHITE,
                    );
                });

                let yaw: f32 = frame.yaw + PI / 2.0; // radians?
                let dir: egui::Vec2 = egui::vec2(yaw.cos(), yaw.sin());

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
    let latest: Arc<Mutex<Option<TelemetryV2>>> = Arc::new(Mutex::new(None));
    let latest_bg: Arc<Mutex<Option<TelemetryV2>>> = latest.clone();

    std::thread::spawn(move || {
        let listener: TcpListener =
            TcpListener::bind("127.0.0.1:5556").expect("Failed to bind GUI listener");
        println!("Telemetry GUI listening on 127.0.0.1:5556");

        let (mut stream, addr) = listener.accept().expect("Failed to accept connection");
        println!("Bridge connected from {:?}", addr);

        let mut buf: [u8; TelemetryV2::SIZE] = [0u8; TelemetryV2::SIZE];

        loop {
            if stream.read_exact(&mut buf).is_err() {
                break;
            }

            let frame: TelemetryV2 =
                unsafe { std::ptr::read_unaligned(buf.as_ptr() as *const TelemetryV2) };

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
            let map = load_map(&_cc.egui_ctx);
            Ok(Box::new(GuiApp {
                latest,
                map,
                zoom: 1.0,
                show_debug: false,
            }))
        }),
    )
}

fn load_map(ctx: &egui::Context) -> TextureHandle {
    // Resolve the map image relative to the executable, falling back to the
    // workspace location so cargo run works during development.
    // TODO: Make the TCP connections bidirectional so that the GUI can request
    // the raw map tile images from ER's files (is this possible?)
    let mut candidates: Vec<std::path::PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("tlb_overworld_map_half.jpg"));
            candidates.push(dir.join("src/assets/tlb_overworld_map_half.jpg"));
        }
    }
    candidates.push(
        std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("src/assets/tlb_overworld_map_half.jpg"),
    );

    let path = candidates.iter().find(|p| p.exists()).expect(
        "could not find tlb_overworld_map_half.jpg (looked next to the executable and in crates/gui/src/assets)",
    );

    let image = image::open(path).expect("map image").to_rgba8();

    let size: [usize; 2] = [image.width() as usize, image.height() as usize];
    let pixels = image.into_raw();

    let color_image = ColorImage::from_rgba_unmultiplied(size, &pixels);

    ctx.load_texture("elden_ring_map", color_image, egui::TextureOptions::LINEAR)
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
fn world_to_map_px(world_x: f32, world_z: f32) -> egui::Vec2 {
    let master_x: f32 = world_x + MASTER_OFFSET_X;
    let master_y: f32 = MASTER_OFFSET_Y - world_z;
    egui::vec2(
        IMG_ORIGIN_X + master_x * IMG_SCALE_X,
        IMG_ORIGIN_Y + master_y * IMG_SCALE_Y,
    )
}
