//! Human-readable output helpers.

use std::fmt::Write as _;

/// A simple left-aligned text table.
pub struct Table {
    headers: Vec<String>,
    rows: Vec<Vec<String>>,
}

impl Table {
    /// Creates a table with the given headers.
    pub fn new(headers: &[&str]) -> Self {
        Self {
            headers: headers.iter().map(|header| header.to_string()).collect(),
            rows: Vec::new(),
        }
    }

    /// Appends a row. Rows may have fewer cells than the header count.
    pub fn push(&mut self, cells: &[String]) {
        self.rows.push(cells.to_vec());
    }

    /// Renders the table with two spaces between columns.
    pub fn render(&self) -> String {
        let columns = self
            .headers
            .len()
            .max(self.rows.iter().map(Vec::len).max().unwrap_or(0));
        let mut widths: Vec<usize> = self.headers.iter().map(String::len).collect();
        widths.resize(columns, 0);
        for row in &self.rows {
            for (index, cell) in row.iter().enumerate() {
                widths[index] = widths[index].max(cell.len());
            }
        }
        let mut out = String::new();
        render_row(&mut out, &self.headers, &widths);
        let separator: Vec<String> = widths.iter().map(|width| "-".repeat(*width)).collect();
        render_row(&mut out, &separator, &widths);
        for row in &self.rows {
            render_row(&mut out, row, &widths);
        }
        out
    }
}

fn render_row(out: &mut String, cells: &[String], widths: &[usize]) {
    for (index, width) in widths.iter().enumerate() {
        if index > 0 {
            out.push_str("  ");
        }
        match cells.get(index) {
            Some(cell) => {
                let _ = write!(out, "{cell:<width$}", width = width);
            }
            None => {
                let _ = write!(out, "{:<width$}", "", width = width);
            }
        }
    }
    // Trim trailing padding so output lines do not end in spaces.
    while out.ends_with(' ') {
        out.pop();
    }
    out.push('\n');
}

/// Formats a byte count with binary units.
pub fn format_bytes(bytes: u64) -> String {
    const KIB: f64 = 1024.0;
    let bytes_f = bytes as f64;
    if bytes_f >= KIB * KIB {
        format!("{:.2} MiB", bytes_f / (KIB * KIB))
    } else if bytes_f >= KIB {
        format!("{:.1} KiB", bytes_f / KIB)
    } else {
        format!("{bytes} B")
    }
}

/// Formats a scale factor as a percentage.
pub fn format_scale(scale: f32) -> String {
    format!("{:.0}%", f64::from(scale) * 100.0)
}

/// Truncates a string to `max` characters, appending an ellipsis.
pub fn truncate(text: &str, max: usize) -> String {
    if text.chars().count() <= max {
        return text.to_string();
    }
    let mut out: String = text.chars().take(max.saturating_sub(1)).collect();
    out.push('…');
    out
}

/// Formats an optional string for a table cell.
pub fn optional(value: Option<&str>) -> String {
    value.map_or_else(|| "-".to_string(), str::to_string)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn table_aligns_columns_and_trims_padding() {
        let mut table = Table::new(&["A", "Long header"]);
        table.push(&["x".to_string(), "y".to_string()]);
        table.push(&["longer".to_string(), "z".to_string()]);
        let rendered = table.render();
        let lines: Vec<&str> = rendered.lines().collect();
        assert_eq!(lines[0], "A       Long header");
        assert_eq!(lines[2], "x       y");
        assert_eq!(lines[3], "longer  z");
        assert!(lines.iter().all(|line| !line.ends_with(' ')));
    }

    #[test]
    fn byte_formatting_uses_binary_units() {
        assert_eq!(format_bytes(512), "512 B");
        assert_eq!(format_bytes(2048), "2.0 KiB");
        assert_eq!(format_bytes(3 * 1024 * 1024), "3.00 MiB");
    }

    #[test]
    fn scale_and_truncation_are_readable() {
        assert_eq!(format_scale(1.0), "100%");
        assert_eq!(format_scale(3.0), "300%");
        assert_eq!(truncate("short", 10), "short");
        assert_eq!(truncate("abcdefgh", 5), "abcd…");
    }

    #[test]
    fn optional_renders_a_dash() {
        assert_eq!(optional(None), "-");
        assert_eq!(optional(Some("x")), "x");
    }
}
