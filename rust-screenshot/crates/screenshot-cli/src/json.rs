//! Minimal JSON writing helpers.
//!
//! The CLI only emits JSON; it never parses it. Escaping is centralized here so
//! window titles, paths, and native error messages cannot break the document.

/// Escapes a string for inclusion between JSON double quotes.
pub fn escape(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for ch in text.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04X}", c as u32)),
            c => out.push(c),
        }
    }
    out
}

/// Returns a JSON string literal.
pub fn string(text: &str) -> String {
    format!("\"{}\"", escape(text))
}

/// Returns a JSON string literal or `null`.
pub fn option(value: Option<&str>) -> String {
    value.map_or_else(|| "null".to_string(), string)
}

/// Returns a JSON boolean.
pub const fn boolean(value: bool) -> &'static str {
    if value {
        "true"
    } else {
        "false"
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strings_are_escaped() {
        assert_eq!(string("plain"), "\"plain\"");
        assert_eq!(string("a\"b\\c\nd"), "\"a\\\"b\\\\c\\nd\"");
        assert_eq!(string("\u{1}"), "\"\\u0001\"");
    }

    #[test]
    fn options_render_as_null_or_string() {
        assert_eq!(option(None), "null");
        assert_eq!(option(Some("x")), "\"x\"");
    }

    #[test]
    fn booleans_use_json_literals() {
        assert_eq!(boolean(true), "true");
        assert_eq!(boolean(false), "false");
    }
}
