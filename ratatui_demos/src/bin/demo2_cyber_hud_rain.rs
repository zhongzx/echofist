use std::io;
use std::time::{Duration, Instant};

use crossterm::event::{self, Event, KeyCode, KeyEventKind};
use rand::rngs::ThreadRng;
use rand::thread_rng;
use ratatui::layout::{Constraint, Direction, Layout, Rect};
use ratatui::prelude::*;
use ratatui::widgets::{Block, Borders, Paragraph, Widget, Wrap};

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

    let tick_rate = Duration::from_millis(85);
    let start = Instant::now();
    let mut last_tick = Instant::now();

    let size = tui.terminal().size()?;
    let mut matrix = MatrixState::new(size.width, size.height);
    matrix.density = 0.10;
    matrix.fade_step = 22;
    matrix.max_trail = 14;

    let mut frame_count: u64 = 0;

    loop {
        let size = tui.terminal().size()?;
        matrix.resize(size.width, size.height);

        let now = Instant::now();
        let uptime = now.duration_since(start);
        frame_count += 1;

        tui.terminal().draw(|f| {
            let root = f.area();
            let rows = Layout::default()
                .direction(Direction::Vertical)
                .constraints([Constraint::Length(9), Constraint::Min(0)])
                .split(root);

            let hud_area = rows[0];
            let bg_area = rows[1];

            f.render_widget(MatrixWidget { state: &matrix }, bg_area);

            let cols = Layout::default()
                .direction(Direction::Horizontal)
                .constraints([
                    Constraint::Percentage(35),
                    Constraint::Percentage(30),
                    Constraint::Percentage(35),
                ])
                .split(hud_area);

            let left = Paragraph::new(vec![
                Line::from(vec![
                    Span::styled("ECHO", Style::default().fg(Color::Cyan)),
                    Span::raw("FIST "),
                    Span::styled("HUD", Style::default().fg(Color::Green)),
                ]),
                Line::from(format!("UPTIME: {:>6.1}s", uptime.as_secs_f32())),
                Line::from(format!("FRAMES: {:>8}", frame_count)),
                Line::from(format!("TERM: {}x{}", size.width, size.height)),
            ])
            .block(
                Block::default()
                    .borders(Borders::ALL)
                    .title(Span::styled("STATUS", Style::default().fg(Color::Green))),
            )
            .wrap(Wrap { trim: true });

            let center = Paragraph::new(vec![
                Line::from(Span::styled(
                    "CYBER CONTROL",
                    Style::default().fg(Color::LightGreen),
                )),
                Line::from("Q / ESC: EXIT"),
                Line::from("TICK: 85ms"),
                Line::from("RAIN: LOCAL BG"),
            ])
            .block(
                Block::default()
                    .borders(Borders::ALL)
                    .title(Span::styled("CORE", Style::default().fg(Color::Green))),
            )
            .wrap(Wrap { trim: true });

            let right = Paragraph::new(vec![
                Line::from(format!("FREQ: {:>7} kHz", 7030)),
                Line::from(format!("WPM : {:>7}", 28)),
                Line::from(format!("SNR : {:>7} dB", 14)),
                Line::from(format!("DE  : {:>7}", "ECHO")),
            ])
            .block(
                Block::default()
                    .borders(Borders::ALL)
                    .title(Span::styled("TELEMETRY", Style::default().fg(Color::Green))),
            )
            .wrap(Wrap { trim: true });

            f.render_widget(left, cols[0]);
            f.render_widget(center, cols[1]);
            f.render_widget(right, cols[2]);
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
