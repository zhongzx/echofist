use rand::Rng;
use ratatui::style::{Color, Style};
use ratatui::text::Span;

#[derive(Clone, Copy, Debug)]
pub struct MatrixCell {
    pub ch: char,
    pub intensity: u8,
    pub head: bool,
}

impl Default for MatrixCell {
    fn default() -> Self {
        Self {
            ch: ' ',
            intensity: 0,
            head: false,
        }
    }
}

#[derive(Clone, Debug)]
pub struct MatrixState {
    pub width: u16,
    pub height: u16,
    pub density: f32,
    pub fade_step: u8,
    pub max_trail: u16,
    cells: Vec<MatrixCell>,
    col_heads: Vec<i16>,
    col_trails: Vec<u16>,
    col_speed_acc: Vec<f32>,
}

impl MatrixState {
    pub fn new(width: u16, height: u16) -> Self {
        let len = width as usize * height as usize;
        Self {
            width,
            height,
            density: 0.35,
            fade_step: 18,
            max_trail: 18,
            cells: vec![MatrixCell::default(); len],
            col_heads: vec![-1; width as usize],
            col_trails: vec![0; width as usize],
            col_speed_acc: vec![0.0; width as usize],
        }
    }

    pub fn resize(&mut self, width: u16, height: u16) {
        if width == self.width && height == self.height {
            return;
        }
        self.width = width;
        self.height = height;
        let len = width as usize * height as usize;
        self.cells = vec![MatrixCell::default(); len];
        self.col_heads = vec![-1; width as usize];
        self.col_trails = vec![0; width as usize];
        self.col_speed_acc = vec![0.0; width as usize];
    }

    pub fn tick<R: Rng>(&mut self, rng: &mut R) {
        for cell in &mut self.cells {
            if cell.intensity > 0 {
                cell.intensity = cell.intensity.saturating_sub(self.fade_step);
                if cell.intensity == 0 {
                    cell.ch = ' ';
                    cell.head = false;
                } else {
                    cell.head = false;
                }
            }
        }

        for x in 0..self.width as usize {
            if self.col_heads[x] < 0 && rng.gen::<f32>() < self.density {
                self.col_heads[x] = 0;
                self.col_trails[x] = rng.gen_range(8..=self.max_trail).max(1);
                self.col_speed_acc[x] = 0.0;
            }

            if self.col_heads[x] < 0 {
                continue;
            }

            let speed = rng.gen_range(0.65..=1.35);
            self.col_speed_acc[x] += speed;
            while self.col_speed_acc[x] >= 1.0 {
                self.col_speed_acc[x] -= 1.0;
                self.advance_column(rng, x);
            }
        }
    }

    fn advance_column<R: Rng>(&mut self, rng: &mut R, x: usize) {
        let y = self.col_heads[x];
        if y >= self.height as i16 {
            self.col_heads[x] = -1;
            return;
        }

        let head_y = y as u16;
        self.activate_cell(rng, x as u16, head_y, 255, true);

        let trail = self.col_trails[x];
        for d in 1..=trail {
            let ty = head_y.saturating_sub(d);
            if ty == head_y && d > 0 {
                break;
            }
            let intensity = 255u16.saturating_sub(d as u16 * 14).min(200) as u8;
            if intensity > 0 {
                self.activate_cell(rng, x as u16, ty, intensity, false);
            }
        }

        self.col_heads[x] += 1;
    }

    fn activate_cell<R: Rng>(
        &mut self,
        rng: &mut R,
        x: u16,
        y: u16,
        intensity: u8,
        head: bool,
    ) {
        if x >= self.width || y >= self.height {
            return;
        }
        let idx = (y as usize) * self.width as usize + (x as usize);
        let ch = random_matrix_char(rng);
        let cell = &mut self.cells[idx];
        cell.ch = ch;
        cell.intensity = cell.intensity.max(intensity);
        cell.head = head;
    }

    pub fn cell(&self, x: u16, y: u16) -> MatrixCell {
        if x >= self.width || y >= self.height {
            return MatrixCell::default();
        }
        self.cells[(y as usize) * self.width as usize + (x as usize)]
    }

    pub fn span_for_cell(&self, cell: MatrixCell) -> Span<'static> {
        if cell.intensity == 0 || cell.ch == ' ' {
            return Span::styled(" ", Style::default());
        }

        let color = if cell.head {
            Color::Rgb(180, 255, 180)
        } else {
            Color::Rgb(0, cell.intensity, 0)
        };
        Span::styled(cell.ch.to_string(), Style::default().fg(color))
    }
}

pub fn random_matrix_char<R: Rng>(rng: &mut R) -> char {
    const CHARS: &[u8] = b"0123456789ABCDEF#$%&@*+-/\\[](){}<>|";
    let i = rng.gen_range(0..CHARS.len());
    CHARS[i] as char
}
