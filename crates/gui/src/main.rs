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
const PLAYER_MARKER_NATIVE_SIZE: [usize; 2] = [72, 150];
const PLAYER_MARKER_DISPLAY_HEIGHT: f32 = 36.0;

// The area digit of overworld cell ids (60: Lands Between, 61: underground).
const AREA_OVERWORLD: u8 = 60;
const AREA_UNDERGROUND: u8 = 61;

type MapTextures = HashMap<&'static str, TextureHandle>;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum PositionSource {
    GameMap,
    WorldFallback,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
enum DisplayMode {
    #[default]
    Automatic,
    AlwaysOverworld,
    AlwaysUnderground,
}

impl DisplayMode {
    fn next(self) -> Self {
        match self {
            Self::Automatic => Self::AlwaysOverworld,
            Self::AlwaysOverworld => Self::AlwaysUnderground,
            Self::AlwaysUnderground => Self::Automatic,
        }
    }

    fn label(self) -> &'static str {
        match self {
            Self::Automatic => "automatic",
            Self::AlwaysOverworld => "always overworld",
            Self::AlwaysUnderground => "always underground",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
struct Camera {
    center: egui::Vec2,
    following: bool,
}

impl Default for Camera {
    fn default() -> Self {
        Self {
            center: egui::vec2(0.0, 0.0),
            following: true,
        }
    }
}

impl Camera {
    fn pan(&mut self, drag_delta: egui::Vec2, zoom: f32) {
        self.center -= drag_delta / zoom;
        self.following = false;
    }

    fn snap_to(&mut self, player_px: egui::Vec2) {
        self.center = player_px;
        self.following = true;
    }

    fn update(&mut self, player_px: egui::Vec2) {
        if self.following {
            self.center = player_px;
        }
    }

    fn map_draw_pos(&self, screen_center: egui::Pos2, zoom: f32) -> egui::Pos2 {
        screen_center - self.center * zoom
    }

    fn player_screen_pos(
        &self,
        screen_center: egui::Pos2,
        player_px: egui::Vec2,
        zoom: f32,
    ) -> egui::Pos2 {
        screen_center + (player_px - self.center) * zoom
    }
}

fn map_viewport(ui: &mut egui::Ui) -> (egui::Rect, egui::Response) {
    let rect = ui.available_rect_before_wrap();
    let response = ui.interact(
        rect,
        egui::Id::new("map_pan"),
        egui::Sense::click_and_drag(),
    );
    (rect, response)
}

fn player_marker_mesh(
    texture_id: egui::TextureId,
    center: egui::Pos2,
    rotation: f32,
) -> egui::Mesh {
    let size = egui::vec2(
        PLAYER_MARKER_DISPLAY_HEIGHT * PLAYER_MARKER_NATIVE_SIZE[0] as f32
            / PLAYER_MARKER_NATIVE_SIZE[1] as f32,
        PLAYER_MARKER_DISPLAY_HEIGHT,
    );
    let rect = egui::Rect::from_center_size(center, size);
    let mut mesh = egui::Mesh::with_texture(texture_id);
    mesh.add_rect_with_uv(
        rect,
        egui::Rect::from_min_max(egui::pos2(0.0, 0.0), egui::pos2(1.0, 1.0)),
        egui::Color32::WHITE,
    );
    mesh.rotate(egui::emath::Rot2::from_angle(rotation), center);
    mesh
}

struct GuiApp {
    latest: Arc<Mutex<Option<TelemetryV3>>>,
    maps: MapTextures,
    player_marker: TextureHandle,
    camera: Camera,
    zoom: f32,
    show_debug: bool,
    display_mode: DisplayMode,
}

impl GuiApp {
    fn handle_hotkeys(&mut self, ctx: &egui::Context) -> bool {
        if ctx.input(|i| i.key_pressed(egui::Key::D)) {
            self.show_debug = !self.show_debug;
        }
        if ctx.input(|i| i.key_pressed(egui::Key::M)) {
            self.display_mode = self.display_mode.next();
        }
        ctx.input(|i| i.key_pressed(egui::Key::F))
    }
}

impl App for GuiApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut Frame) {
        let snap_to_player = self.handle_hotkeys(ctx);

        if self.show_debug {
            egui::TopBottomPanel::top("debug").show(ctx, |ui: &mut egui::Ui| {
                let guard = self.latest.lock().unwrap();
                match guard.as_ref() {
                    Some(frame) => {
                        let (world_x, world_z) = frame_to_world(frame);
                        let world_map_px = world_to_master_px(world_x, world_z);
                        let (selected_px, source) =
                            frame_to_master_px(frame, self.display_mode);
                        let active_master = selected_master(frame, self.display_mode);
                        ui.label(format!(
                            "display mode {} -> active layer {active_master} (M to cycle)",
                            self.display_mode.label()
                        ));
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
                                    frame.underground & 1,
                                    source,
                                ));
                                if !NATIVE_MASTERS.contains(&master) {
                                    ui.label(format!(
                                        "native {master} artwork is not loaded; world fallback is unverified"
                                    ));
                                }
                                if source == PositionSource::GameMap && active_master != master {
                                    ui.label(format!(
                                        "forced layer {active_master} reuses shared base-game pixels from {master}"
                                    ));
                                }
                                if self.display_mode != DisplayMode::Automatic
                                    && !matches!(master, "M00" | "M01")
                                {
                                    ui.label(
                                        "forced base-game layers cannot reuse DLC pixels; fallback is unverified",
                                    );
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
                let (player_px, source) = frame_to_master_px(frame, self.display_mode);
                let active_master = selected_master(frame, self.display_mode);
                let source_label = match source {
                    PositionSource::GameMap => "game map pixel",
                    PositionSource::WorldFallback => "world fallback (unverified)",
                };
                let mut snap_button_clicked = false;
                ui.horizontal(|ui| {
                    snap_button_clicked = ui.button("Snap to player (F)").clicked();
                    ui.label(if self.camera.following {
                        "Following player"
                    } else {
                        "Free pan"
                    });
                });
                ui.label(format!(
                    "Map layer: {active_master}  Position source: {source_label}"
                ));
                ui.label(format!(
                    "Display mode: {} (M to cycle)",
                    self.display_mode.label()
                ));

                let (map_rect, map_response) = map_viewport(ui);
                let screen_center: egui::Pos2 = map_rect.center();
                if map_response.dragged() {
                    self.camera.pan(map_response.drag_delta(), self.zoom);
                }
                if snap_to_player || snap_button_clicked {
                    self.camera.snap_to(player_px);
                }
                self.camera.update(player_px);

                let map_draw_pos = self.camera.map_draw_pos(screen_center, self.zoom);
                let marker_screen_pos =
                    self.camera
                        .player_screen_pos(screen_center, player_px, self.zoom);
                let map_size: egui::Vec2 = egui::vec2(MASTER_PX, MASTER_PX) * self.zoom;
                let map_texture = self
                    .maps
                    .get(active_master)
                    .expect("native map texture missing");

                ui.allocate_ui(ui.available_size(), |ui| {
                    ui.painter().image(
                        map_texture.id(),
                        egui::Rect::from_min_size(map_draw_pos, map_size),
                        egui::Rect::from_min_max(egui::pos2(0.0, 0.0), egui::pos2(1.0, 1.0)),
                        egui::Color32::WHITE,
                    );
                });

                let rotation = frame_to_marker_rotation(frame, source);
                ui.painter().add(egui::Shape::mesh(player_marker_mesh(
                    self.player_marker.id(),
                    marker_screen_pos,
                    rotation,
                )));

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
            let player_marker = load_player_marker(&_cc.egui_ctx);
            Ok(Box::new(GuiApp {
                latest,
                maps,
                player_marker,
                camera: Camera::default(),
                zoom: 1.0,
                show_debug: false,
                display_mode: DisplayMode::default(),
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

fn load_asset(
    ctx: &egui::Context,
    texture_name: &str,
    filename: &str,
) -> (TextureHandle, [usize; 2]) {
    let mut candidates: Vec<std::path::PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join(filename));
            candidates.push(dir.join("../../.map-assets/cache").join(filename));
        }
    }
    candidates.push(
        std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../.map-assets/cache")
            .join(filename),
    );

    let path = candidates
        .iter()
        .find(|path| path.is_file())
        .unwrap_or_else(|| panic!("could not find {filename}; looked in {candidates:?}"));
    let image = image::open(path)
        .unwrap_or_else(|error| panic!("failed to load {}: {error}", path.display()))
        .to_rgba8();
    let size: [usize; 2] = [image.width() as usize, image.height() as usize];
    let pixels = image.into_raw();
    let color_image = ColorImage::from_rgba_unmultiplied(size, &pixels);
    let texture = ctx.load_texture(texture_name, color_image, egui::TextureOptions::LINEAR);
    (texture, size)
}

/// Load one stitched native master generated from the local game install.
fn load_map(ctx: &egui::Context, master: &'static str) -> TextureHandle {
    let filename = format!("master_{master}.png");
    let (texture, size) = load_asset(ctx, master, &filename);
    assert_eq!(
        size, [MASTER_PX as usize; 2],
        "native {master} master has unexpected dimensions"
    );
    texture
}

/// Load the native `MENU_MAP_Player_01` sprite extracted from the game atlas.
fn load_player_marker(ctx: &egui::Context) -> TextureHandle {
    let (texture, size) = load_asset(ctx, "player_marker", "player_marker.png");
    assert_eq!(
        size, PLAYER_MARKER_NATIVE_SIZE,
        "native player marker has unexpected dimensions"
    );
    texture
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

fn selected_master(frame: &TelemetryV3, mode: DisplayMode) -> &'static str {
    match mode {
        DisplayMode::Automatic => frame
            .map_master()
            .filter(|master| NATIVE_MASTERS.contains(master))
            .unwrap_or("M00"),
        DisplayMode::AlwaysOverworld => "M00",
        DisplayMode::AlwaysUnderground => "M01",
    }
}

/// Return a pixel in the shared base-game master space.
///
/// M00 and M01 use the same 10496-square affine, so changing between those
/// layers needs no numeric transform. DLC map families are deliberately not
/// accepted here.
fn shared_base_game_pixel(frame: &TelemetryV3, target_master: &str) -> Option<egui::Vec2> {
    let current_master = frame.map_master()?;
    if !matches!(current_master, "M00" | "M01") || !matches!(target_master, "M00" | "M01") {
        return None;
    }
    Some(egui::vec2(frame.map_x, frame.map_y))
}

fn frame_to_master_px(frame: &TelemetryV3, mode: DisplayMode) -> (egui::Vec2, PositionSource) {
    let active_master = selected_master(frame, mode);
    if let Some(map_px) = shared_base_game_pixel(frame, active_master) {
        return (map_px, PositionSource::GameMap);
    }
    let (world_x, world_z) = frame_to_world(frame);
    (
        world_to_master_px(world_x, world_z),
        PositionSource::WorldFallback,
    )
}

fn frame_to_direction(frame: &TelemetryV3, source: PositionSource) -> f32 {
    match source {
        PositionSource::GameMap => (frame.map_angle_deg - 90.0).to_radians(),
        PositionSource::WorldFallback => frame.yaw + PI / 2.0,
    }
}

/// Rotate the native upward-facing sprite into the telemetry direction.
fn frame_to_marker_rotation(frame: &TelemetryV3, source: PositionSource) -> f32 {
    frame_to_direction(frame, source) + PI / 2.0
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
    fn display_mode_cycles_through_all_three_modes() {
        let mut mode = DisplayMode::default();
        assert_eq!(mode, DisplayMode::Automatic);
        mode = mode.next();
        assert_eq!(mode, DisplayMode::AlwaysOverworld);
        mode = mode.next();
        assert_eq!(mode, DisplayMode::AlwaysUnderground);
        mode = mode.next();
        assert_eq!(mode, DisplayMode::Automatic);
    }

    #[test]
    fn native_marker_rotation_matches_telemetry_angles() {
        let mut frame = TelemetryV3::default();
        frame.map_angle_deg = 142.0;
        frame.yaw = 0.25;

        assert!(
            (frame_to_marker_rotation(&frame, PositionSource::GameMap) - 142.0f32.to_radians())
                .abs()
                < 1e-6
        );
        assert!(
            (frame_to_marker_rotation(&frame, PositionSource::WorldFallback) - (frame.yaw + PI))
                .abs()
                < 1e-6
        );
    }

    #[test]
    fn native_marker_mesh_preserves_aspect_and_rotates_around_player() {
        let center = egui::pos2(400.0, 300.0);
        let unrotated = player_marker_mesh(egui::TextureId::default(), center, 0.0);
        let bounds = unrotated.calc_bounds();
        let expected_width = PLAYER_MARKER_DISPLAY_HEIGHT * PLAYER_MARKER_NATIVE_SIZE[0] as f32
            / PLAYER_MARKER_NATIVE_SIZE[1] as f32;
        assert!((bounds.width() - expected_width).abs() < 1e-4);
        assert!((bounds.height() - PLAYER_MARKER_DISPLAY_HEIGHT).abs() < 1e-4);

        let rotated = player_marker_mesh(egui::TextureId::default(), center, PI / 2.0);
        assert_eq!(rotated.vertices.len(), 4);
        assert_eq!(rotated.indices.len(), 6);
        let top_midpoint = egui::pos2(
            (rotated.vertices[0].pos.x + rotated.vertices[1].pos.x) / 2.0,
            (rotated.vertices[0].pos.y + rotated.vertices[1].pos.y) / 2.0,
        );
        let half_height = PLAYER_MARKER_DISPLAY_HEIGHT / 2.0;
        assert!((top_midpoint.x - (center.x + half_height)).abs() < 1e-4);
        assert!((top_midpoint.y - center.y).abs() < 1e-4);

        let average_x = rotated
            .vertices
            .iter()
            .map(|vertex| vertex.pos.x)
            .sum::<f32>()
            / 4.0;
        let average_y = rotated
            .vertices
            .iter()
            .map(|vertex| vertex.pos.y)
            .sum::<f32>()
            / 4.0;
        assert!((average_x - center.x).abs() < 1e-4);
        assert!((average_y - center.y).abs() < 1e-4);
    }

    #[test]
    fn f_key_requests_snap_to_player() {
        let ctx = egui::Context::default();
        let player_marker = ctx.load_texture(
            "test-player-marker",
            ColorImage::new([1, 1], vec![egui::Color32::WHITE]),
            egui::TextureOptions::LINEAR,
        );
        let mut app = GuiApp {
            latest: Arc::new(Mutex::new(None)),
            maps: HashMap::new(),
            player_marker,
            camera: Camera::default(),
            zoom: 1.0,
            show_debug: false,
            display_mode: DisplayMode::default(),
        };
        let mut snap_requested = false;

        let _ = ctx.run(
            egui::RawInput {
                events: vec![egui::Event::Key {
                    key: egui::Key::F,
                    physical_key: None,
                    pressed: true,
                    repeat: false,
                    modifiers: egui::Modifiers::default(),
                }],
                ..Default::default()
            },
            |ctx| {
                snap_requested = app.handle_hotkeys(ctx);
            },
        );

        assert!(snap_requested);
    }

    #[test]
    fn map_drag_surface_does_not_steal_snap_button_clicks() {
        fn run_ui(
            ctx: &egui::Context,
            button_rect: &mut egui::Rect,
            map_rect: &mut egui::Rect,
            button_clicked: &mut bool,
        ) {
            egui::CentralPanel::default().show(ctx, |ui| {
                ui.heading("Elden Ring Telemetry");
                ui.horizontal(|ui| {
                    let response = ui.button("Snap to player (F)");
                    *button_rect = response.rect;
                    *button_clicked |= response.clicked();
                    ui.label("Free pan");
                });
                ui.label("Map layer: M00");
                ui.label("Display mode: automatic (M to cycle)");
                let (rect, _) = map_viewport(ui);
                *map_rect = rect;
            });
        }

        let ctx = egui::Context::default();
        let mut button_rect = egui::Rect::NOTHING;
        let mut map_rect = egui::Rect::NOTHING;
        let mut button_clicked = false;
        let input = |events: Vec<egui::Event>| egui::RawInput {
            screen_rect: Some(egui::Rect::from_min_size(
                egui::pos2(0.0, 0.0),
                egui::vec2(800.0, 600.0),
            )),
            events,
            ..Default::default()
        };

        let _ = ctx.run(input(Vec::new()), |ctx| {
            run_ui(ctx, &mut button_rect, &mut map_rect, &mut button_clicked);
        });
        assert!(button_rect.is_positive());
        assert!(!map_rect.contains(button_rect.center()));

        let click_pos = button_rect.center();
        let _ = ctx.run(
            input(vec![
                egui::Event::PointerMoved(click_pos),
                egui::Event::PointerButton {
                    pos: click_pos,
                    button: egui::PointerButton::Primary,
                    pressed: true,
                    modifiers: egui::Modifiers::default(),
                },
            ]),
            |ctx| {
                run_ui(ctx, &mut button_rect, &mut map_rect, &mut button_clicked);
            },
        );
        let _ = ctx.run(
            input(vec![egui::Event::PointerButton {
                pos: click_pos,
                button: egui::PointerButton::Primary,
                pressed: false,
                modifiers: egui::Modifiers::default(),
            }]),
            |ctx| {
                run_ui(ctx, &mut button_rect, &mut map_rect, &mut button_clicked);
            },
        );

        assert!(button_clicked);
    }

    #[test]
    fn automatic_mode_uses_the_current_loaded_layer() {
        for (map_id, underground, master) in [(0, 0, "M00"), (0, 1, "M01")] {
            let mut frame = TelemetryV3::default();
            frame.map_valid = 1;
            frame.map_id = map_id;
            frame.underground = underground;
            frame.map_x = 3699.2;
            frame.map_y = 7350.1;
            frame.map_angle_deg = 142.0;

            assert_eq!(frame.map_master(), Some(master));
            assert_eq!(selected_master(&frame, DisplayMode::Automatic), master);
            let (map_px, source) = frame_to_master_px(&frame, DisplayMode::Automatic);
            assert_eq!(source, PositionSource::GameMap);
            assert_eq!(map_px, egui::vec2(3699.2, 7350.1));
            assert_eq!(frame_to_direction(&frame, source), 52.0f32.to_radians());
        }
    }

    #[test]
    fn forced_modes_reuse_shared_base_game_pixels_in_both_directions() {
        let mut frame = TelemetryV3::default();
        frame.map_valid = 1;
        frame.map_id = 0;
        frame.underground = 1;
        frame.map_x = 4578.2;
        frame.map_y = 7030.8;
        frame.map_angle_deg = 130.6;

        let (map_px, source) = frame_to_master_px(&frame, DisplayMode::AlwaysOverworld);
        assert_eq!(selected_master(&frame, DisplayMode::AlwaysOverworld), "M00");
        assert_eq!(source, PositionSource::GameMap);
        assert_eq!(map_px, egui::vec2(4578.2, 7030.8));
        assert!((frame_to_direction(&frame, source) - 40.6f32.to_radians()).abs() < 1e-6);

        frame.underground = 0;
        let (map_px, source) = frame_to_master_px(&frame, DisplayMode::AlwaysUnderground);
        assert_eq!(
            selected_master(&frame, DisplayMode::AlwaysUnderground),
            "M01"
        );
        assert_eq!(source, PositionSource::GameMap);
        assert_eq!(map_px, egui::vec2(4578.2, 7030.8));
        assert!((frame_to_direction(&frame, source) - 40.6f32.to_radians()).abs() < 1e-6);
    }

    #[test]
    fn world_fallback_is_used_without_a_valid_loaded_pixel() {
        let mut frame = TelemetryV3::default();
        frame.block_origin = (60 << 24) | (51 << 16) | (45 << 8);

        let (map_px, source) = frame_to_master_px(&frame, DisplayMode::Automatic);
        assert_eq!(source, PositionSource::WorldFallback);
        assert_eq!(map_px, egui::vec2(6016.0, 4992.0));

        let (map_px, source) = frame_to_master_px(&frame, DisplayMode::AlwaysUnderground);
        assert_eq!(
            selected_master(&frame, DisplayMode::AlwaysUnderground),
            "M01"
        );
        assert_eq!(source, PositionSource::WorldFallback);
        assert_eq!(map_px, egui::vec2(6016.0, 4992.0));
    }

    #[test]
    fn forced_base_game_modes_do_not_reuse_dlc_pixels() {
        let mut frame = TelemetryV3::default();
        frame.map_valid = 1;
        frame.map_id = 10;
        frame.map_x = 100.0;
        frame.map_y = 100.0;
        assert_eq!(frame.map_master(), Some("M10"));

        for mode in [DisplayMode::AlwaysOverworld, DisplayMode::AlwaysUnderground] {
            assert_eq!(
                frame_to_master_px(&frame, mode).1,
                PositionSource::WorldFallback
            );
        }
    }

    #[test]
    fn camera_follows_player_until_dragged() {
        let mut camera = Camera::default();
        let player = egui::vec2(100.0, 200.0);
        camera.update(player);
        assert!(camera.following);
        assert_eq!(camera.center, player);

        camera.pan(egui::vec2(20.0, -10.0), 2.0);
        assert!(!camera.following);
        assert_eq!(camera.center, egui::vec2(90.0, 205.0));

        camera.update(egui::vec2(500.0, 500.0));
        assert_eq!(camera.center, egui::vec2(90.0, 205.0));
    }

    #[test]
    fn drag_moves_map_and_marker_by_the_same_screen_delta() {
        let mut camera = Camera::default();
        let player = egui::vec2(1000.0, 1200.0);
        let screen_center = egui::pos2(400.0, 300.0);
        let zoom = 2.0;
        let drag = egui::vec2(100.0, 50.0);
        camera.snap_to(player);

        let map_before = camera.map_draw_pos(screen_center, zoom);
        let marker_before = camera.player_screen_pos(screen_center, player, zoom);
        camera.pan(drag, zoom);
        let map_after = camera.map_draw_pos(screen_center, zoom);
        let marker_after = camera.player_screen_pos(screen_center, player, zoom);

        assert_eq!(map_after - map_before, drag);
        assert_eq!(marker_after - marker_before, drag);
    }

    #[test]
    fn snap_to_player_restores_follow_and_centers_marker() {
        let mut camera = Camera::default();
        let player = egui::vec2(3699.2, 7350.1);
        let screen_center = egui::pos2(400.0, 300.0);
        camera.update(player);
        camera.pan(egui::vec2(200.0, 100.0), 1.0);
        assert!(!camera.following);

        camera.snap_to(player);
        assert!(camera.following);
        assert_eq!(camera.center, player);
        assert_eq!(
            camera.player_screen_pos(screen_center, player, 1.0),
            screen_center
        );

        camera.update(egui::vec2(3700.2, 7351.1));
        assert_eq!(camera.center, egui::vec2(3700.2, 7351.1));
    }
}
