use std::io;
use std::time::{Duration, Instant};

use crossterm::event::{self, Event, KeyCode, KeyEventKind};
use rand::rngs::ThreadRng;
use rand::thread_rng;
use ratatui::layout::Rect;
use ratatui::prelude::*;
use ratatui::widgets::Widget;

use ratatui_demos::matrix::MatrixState;
use ratatui_demos::tui::Tui;

fn parse_seconds() -> Option<u64> {
    let mut it = std::env::args().skip(1);
    while let Some(arg) = it.next() {
        if arg == "--seconds" {
            return it.next().and_then(|s| s.parse::<u64>().ok());
        }
    }
    None
}

struct MatrixWidget<'a> {
    state: &'a MatrixState,
}

impl<'a> Widget for MatrixWidget<'a> {
    fn render(self, area: Rect, buf: &mut Buffer) {
        for y in 0..area.height {
            for x in 0..area.width {
                let cell = self.state.cell(x, y);
                let span = self.state.span_for_cell(cell);
                let ch = span.content.chars().next().unwrap_or(' ');
                buf[(area.x + x, area.y + y)].set_char(ch);
                buf[(area.x + x, area.y + y)].set_style(span.style);
            }
        }
    }
}

fn main() -> io::Result<()> {
    let auto_seconds = parse_seconds();
    let mut tui = Tui::enter()?;
    let mut rng: ThreadRng = thread_rng();

    let mut last_tick = Instant::now();
    let tick_rate = Duration::from_millis(70);
    let start = Instant::now();

    let size = tui.terminal().size()?;
    let mut matrix = MatrixState::new(size.width, size.height);
    matrix.density = 0.30;
    matrix.fade_step = 20;
    matrix.max_trail = 20;

    loop {
        let size = tui.terminal().size()?;
        matrix.resize(size.width, size.height);

        tui.terminal().draw(|f| {
            let area = f.area();
            f.render_widget(MatrixWidget { state: &matrix }, area);
        })?;

        if let Some(s) = auto_seconds {
            if start.elapsed() >= Duration::from_secs(s) {
                break;
            }
        }

        let timeout = tick_rate.saturating_sub(last_tick.elapsed());
        if event::poll(timeout)? {
            if let Event::Key(k) = event::read()? {
                if k.kind == KeyEventKind::Press {
                    match k.code {
                        KeyCode::Char('q') | KeyCode::Esc => break,
                        _ => {}
                    }
                }
            }
        }

        if last_tick.elapsed() >= tick_rate {
            matrix.tick(&mut rng);
            last_tick = Instant::now();
        }
    }

    tui.exit()
}
