//! The opening scene: a pixel landscape, two pixels a cell, that plays until the first key and then stands still.
//!
//! A scene's file, packed with zlib: `ABCS`, version, width, height, how many frames, how many colours; the colours;
//! the first frame, a colour's number a pixel; then each frame's changes, as places and new colours. The last
//! frame's lead back to the first.

use ratatui::buffer::Buffer;
use ratatui::style::{Color, Style};
use std::io::Read;

/// A scene's own picture is this wide, in the middle of the art, which carries it on to each side.
const MIDDLE: usize = 96;
const CUT_FROM: u16 = 58;
const ROWS_FROM: u16 = 32;

macro_rules! files {
    ($($name:literal)*) => {
        &[$(($name, include_bytes!(concat!("../../src/agent_bridge/chat/scene_data/", $name, ".bin")))),*]
    };
}
static FILES: &[(&str, &[u8])] = files!(
    "alien" "aurora" "autumn" "cabin-dawn" "cabin-day" "cabin-night" "deer"
    "desert-day" "desert-night" "desert-twilight" "fireflies" "fjord" "golden" "lavender"
    "lighthouse" "mint" "navy" "rain" "rose" "sakura" "violet"
);

pub struct Scene {
    width: usize,
    height: usize,
    colours: Vec<Color>,
    pixels: Vec<u8>,
    changes: Vec<Vec<(usize, u8)>>,
    frame: usize,
    focus: usize,
    pub moving: bool,
}

impl Scene {
    /// The scene of a look; `focus` is the column of its middle picture a narrow window is cut around.
    pub fn of(look: &str, focus: usize) -> Option<Scene> {
        let packed = FILES.iter().find(|(name, _)| *name == look)?.1;
        let mut data = Vec::new();
        flate2::read::ZlibDecoder::new(packed).read_to_end(&mut data).ok()?;
        Scene::parse(&data, focus)
    }

    fn parse(data: &[u8], focus: usize) -> Option<Scene> {
        if data.get(..4)? != b"ABCS" || *data.get(4)? != 1 {
            return None;
        }
        let (width, height) = (*data.get(5)? as usize, *data.get(6)? as usize);
        let count = u16::from_le_bytes([*data.get(7)?, *data.get(8)?]) as usize;
        let many = *data.get(9)? as usize;
        let mut at = 10;
        let colours = data.get(at..at + 3 * many)?.chunks(3).map(|c| Color::Rgb(c[0], c[1], c[2])).collect::<Vec<_>>();
        at += 3 * many;
        let pixels = data.get(at..at + width * height)?.to_vec();
        at += width * height;
        let fine = |value: u8| (value as usize) < colours.len();
        if width == 0 || count == 0 || !pixels.iter().all(|p| fine(*p)) {
            return None;
        }
        let mut changes = Vec::with_capacity(count);
        for _ in 0..count {
            let n = u16::from_le_bytes([*data.get(at)?, *data.get(at + 1)?]) as usize;
            at += 2;
            let mut frame = Vec::with_capacity(n);
            for c in data.get(at..at + 3 * n)?.chunks(3) {
                let place = u16::from_le_bytes([c[0], c[1]]) as usize;
                if place >= pixels.len() || !fine(c[2]) {
                    return None;
                }
                frame.push((place, c[2]));
            }
            at += 3 * n;
            changes.push(frame);
        }
        changes.rotate_right(1); // as `step` reads them: frame 0's are the ones that lead back to it
        let focus = focus + width.saturating_sub(MIDDLE) / 2;
        Some(Scene { width, height, colours, pixels, changes, frame: 0, focus, moving: true })
    }

    pub fn step(&mut self) {
        self.frame = (self.frame + 1) % self.changes.len();
        for (place, value) in &self.changes[self.frame] {
            self.pixels[*place] = *value;
        }
    }

    pub fn rows(&self, columns: u16, window_rows: u16) -> u16 {
        if columns >= CUT_FROM && window_rows >= ROWS_FROM { (self.height / 2) as u16 } else { 0 }
    }

    /// The picture's column drawn in each cell: cut around the focus when the window is narrower, turned round past
    /// each edge when it is wider.
    fn column(&self, cell: usize, columns: usize) -> usize {
        let w = self.width as i64;
        if columns <= self.width {
            let start = (self.focus as i64 - columns as i64 / 2).clamp(0, w - columns as i64);
            return (start + cell as i64) as usize;
        }
        let x = (cell as i64 - (columns as i64 - w) / 2).rem_euclid(2 * w);
        (if x < w { x } else { 2 * w - x - 1 }) as usize
    }

    pub fn draw_line(&self, buf: &mut Buffer, x: u16, y: u16, columns: u16, line: usize) {
        let (top, bottom) = (2 * line * self.width, (2 * line + 1) * self.width);
        for cell in 0..columns {
            let px = self.column(cell as usize, columns as usize);
            let (a, b) = (self.pixels[top + px] as usize, self.pixels[bottom + px] as usize);
            if let Some(c) = buf.cell_mut((x + cell, y)) {
                c.set_symbol("▀").set_style(Style::new().fg(self.colours[a]).bg(self.colours[b]));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_scene_file_reads_and_comes_round_to_its_first_frame() {
        for look in crate::theme::Themes::read().looks {
            let mut scene = Scene::of(&look.id, 50).expect("a scene for every look");
            let first = scene.pixels.clone();
            for _ in 0..scene.changes.len() {
                scene.step();
            }
            assert_eq!(scene.pixels, first, "{}", look.id);
            for columns in [58, 97, 240, 300] {
                assert!((0..columns).all(|c| scene.column(c, columns) < scene.width));
            }
        }
    }

    #[test]
    fn a_broken_file_is_refused() {
        assert!(Scene::parse(b"ABCS\x01\x04\x04\x01\x00\x01abc", 1).is_none());
        assert!(Scene::parse(b"nonsense", 1).is_none());
    }
}
