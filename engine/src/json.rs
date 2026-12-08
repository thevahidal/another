/// Writes `text` exactly as Python's `json.dumps` does.
pub fn write_string(output: &mut Vec<u8>, text: &str) {
    output.push(b'"');
    let mut copied = 0;
    for (index, character) in text.char_indices() {
        if matches!(character, ' '..='~') && !matches!(character, '"' | '\\') {
            continue;
        }
        output.extend_from_slice(&text.as_bytes()[copied..index]);
        copied = index + character.len_utf8();
        match character {
            '"' => output.extend_from_slice(b"\\\""),
            '\\' => output.extend_from_slice(b"\\\\"),
            '\n' => output.extend_from_slice(b"\\n"),
            '\r' => output.extend_from_slice(b"\\r"),
            '\t' => output.extend_from_slice(b"\\t"),
            '\x08' => output.extend_from_slice(b"\\b"),
            '\x0c' => output.extend_from_slice(b"\\f"),
            _ => {
                for unit in character.encode_utf16(&mut [0; 2]) {
                    write_unicode_escape(output, *unit);
                }
            }
        }
    }
    output.extend_from_slice(&text.as_bytes()[copied..]);
    output.push(b'"');
}

fn write_unicode_escape(output: &mut Vec<u8>, unit: u16) {
    let digit = |shift: u16| b"0123456789abcdef"[(unit >> shift & 15) as usize];
    output.extend_from_slice(&[b'\\', b'u', digit(12), digit(8), digit(4), digit(0)]);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn escapes_like_json_dumps() {
        let cases = [
            ("", r#""""#),
            ("plain ~", r#""plain ~""#),
            ("a\"b\\c/", r#""a\"b\\c/""#),
            ("\n\r\t\u{8}\u{c}", r#""\n\r\t\b\f""#),
            ("\0\u{1f}\u{7f}", r#""\u0000\u001f\u007f""#),
            ("caf\u{e9}!", r#""caf\u00e9!""#),
            ("\u{fffd}\u{1f600}", r#""\ufffd\ud83d\ude00""#),
        ];
        for (text, expected) in cases {
            let mut output = Vec::new();
            write_string(&mut output, text);
            assert_eq!(String::from_utf8(output).unwrap(), expected);
        }
    }
}
