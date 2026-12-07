//! Neon-on-black theme palette and shared Ratatui UI helpers.

use ratatui::{
    style::{Color, Modifier, Style},
    text::{Line, Span},
    widgets::{Block, BorderType, Borders},
};

pub const NEON_GREEN: Color = Color::Rgb(0x00, 0xFF, 0x41);
pub const NEON_MAGENTA: Color = Color::Rgb(0xFF, 0x00, 0xFF);
pub const NEON_CYAN: Color = Color::Rgb(0x00, 0xFF, 0xFF);
pub const NEON_ORANGE: Color = Color::Rgb(0xFF, 0x66, 0x00);
pub const NEON_YELLOW: Color = Color::Rgb(0xFF, 0xFF, 0x00);
pub const DIM_GREY: Color = Color::Rgb(0x55, 0x55, 0x55);

pub fn kv(k: &str, v: &str) -> Line<'static> {
    Line::from(vec![
        Span::styled(k.to_string(), Style::default().fg(NEON_YELLOW)),
        Span::raw(v.to_string()),
    ])
}

pub fn fancy_block(title: &str, col: Color) -> Block<'static> {
    Block::default()
        .borders(Borders::ALL)
        .border_type(BorderType::Rounded)
        .border_style(Style::default().fg(col))
        .title(Span::styled(
            title.to_string(),
            Style::default().fg(col).add_modifier(Modifier::BOLD),
        ))
}
