use memchr::{memchr, memchr2, memmem};

pub const MAX_HEAD: usize = 16 * 1024;
pub const MAX_BODY: usize = 1024 * 1024;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Method {
    Get,
    Post,
    Put,
    Patch,
    Delete,
    Options,
    Head,
    Other,
}

impl Method {
    pub const ALL: [Method; 8] = [
        Method::Get,
        Method::Post,
        Method::Put,
        Method::Patch,
        Method::Delete,
        Method::Options,
        Method::Head,
        Method::Other,
    ];

    pub fn from_bytes(name: &[u8]) -> Method {
        match name {
            b"GET" => Method::Get,
            b"POST" => Method::Post,
            b"PUT" => Method::Put,
            b"PATCH" => Method::Patch,
            b"DELETE" => Method::Delete,
            b"OPTIONS" => Method::Options,
            b"HEAD" => Method::Head,
            _ => Method::Other,
        }
    }
}

#[derive(Debug, PartialEq)]
pub struct Request<'a> {
    pub method: Method,
    /// Still percent-encoded, like the query string.
    pub path: &'a [u8],
    pub query: &'a [u8],
    /// The header lines, each with its line break.
    pub headers: &'a [u8],
    pub head_len: usize,
    pub body_len: usize,
    /// Whether the last `content-type` contains `application/json`.
    pub is_json: bool,
    pub http10: bool,
    pub keep_alive: bool,
    pub expect_continue: bool,
}

/// `Ok(None)` means more bytes are needed. `Err` is the status to reject with.
pub fn parse(input: &[u8]) -> Result<Option<Request<'_>>, u16> {
    match parse_head(input) {
        Ok(None) if input.len() >= MAX_HEAD => Err(431),
        result => result,
    }
}

fn parse_head(input: &[u8]) -> Result<Option<Request<'_>>, u16> {
    let mut rest = input;
    while let Some(after) = rest.strip_prefix(b"\r\n") {
        rest = after;
    }

    let Some(line) = next_line(&mut rest)? else {
        return Ok(None);
    };
    let (method, (path, query), http10) = parse_request_line(line)?;
    let headers_start = input.len() - rest.len();

    let mut hosts = 0;
    let mut body_len = None;
    let mut close = false;
    let mut keep_alive = false;
    let mut expect_continue = false;
    let mut is_json = false;

    loop {
        let Some(line) = next_line(&mut rest)? else {
            return Ok(None);
        };
        if line.is_empty() {
            break;
        }
        let (name, value) = parse_header(line)?;

        // Comparing lengths first skips most headers cheaply.
        match name.len() {
            4 if name.eq_ignore_ascii_case(b"host") => hosts += 1,
            6 if name.eq_ignore_ascii_case(b"expect") => {
                expect_continue = !http10 && value.eq_ignore_ascii_case(b"100-continue");
            }
            10 if name.eq_ignore_ascii_case(b"connection") => {
                for option in value.split(|&byte| byte == b',').map(<[u8]>::trim_ascii) {
                    close |= option.eq_ignore_ascii_case(b"close");
                    keep_alive |= option.eq_ignore_ascii_case(b"keep-alive");
                }
            }
            12 if name.eq_ignore_ascii_case(b"content-type") => {
                is_json = memmem::find(value, b"application/json").is_some();
            }
            14 if name.eq_ignore_ascii_case(b"content-length") => {
                if body_len.is_some() {
                    return Err(400);
                }
                body_len = Some(parse_content_length(value)?);
            }
            17 if name.eq_ignore_ascii_case(b"transfer-encoding") => return Err(501),
            _ => {}
        }
    }

    if hosts > 1 || (hosts == 0 && !http10) {
        return Err(400);
    }

    Ok(Some(Request {
        method,
        path,
        query,
        headers: &input[headers_start..input.len() - rest.len()],
        head_len: input.len() - rest.len(),
        body_len: body_len.unwrap_or(0),
        is_json,
        http10,
        keep_alive: !close && (keep_alive || !http10),
        expect_continue,
    }))
}

fn next_line<'a>(rest: &mut &'a [u8]) -> Result<Option<&'a [u8]>, u16> {
    let Some(end) = memchr(b'\n', rest) else {
        return Ok(None);
    };
    let line = rest[..end].strip_suffix(b"\r").ok_or(400u16)?;
    *rest = &rest[end + 1..];
    Ok(Some(line))
}

type Target<'a> = (&'a [u8], &'a [u8]);

fn parse_request_line(line: &[u8]) -> Result<(Method, Target<'_>, bool), u16> {
    let mut parts = line.split(|&byte| byte == b' ');
    let (Some(method), Some(target), Some(version), None) =
        (parts.next(), parts.next(), parts.next(), parts.next())
    else {
        return Err(400);
    };

    if method.is_empty() || !method.iter().all(|&byte| is_token(byte)) {
        return Err(400);
    }
    if !target.iter().all(u8::is_ascii_graphic) {
        return Err(400);
    }
    let http10 = match version {
        b"HTTP/1.1" => false,
        b"HTTP/1.0" => true,
        _ if version.starts_with(b"HTTP/") => return Err(505),
        _ => return Err(400),
    };
    Ok((Method::from_bytes(method), parse_target(target)?, http10))
}

/// Splits the target into path and query string.
fn parse_target(target: &[u8]) -> Result<Target<'_>, u16> {
    let (path, query) = match memchr(b'?', target) {
        Some(index) => (&target[..index], &target[index + 1..]),
        None => (target, &b""[..]),
    };
    if path.starts_with(b"/") || path == b"*" {
        return Ok((path, query));
    }
    let after_scheme = strip_prefix_ignore_case(path, b"http://")
        .or_else(|| strip_prefix_ignore_case(path, b"https://"))
        .ok_or(400u16)?;
    let path = memchr(b'/', after_scheme).map_or(&b"/"[..], |start| &after_scheme[start..]);
    Ok((path, query))
}

fn strip_prefix_ignore_case<'a>(text: &'a [u8], prefix: &[u8]) -> Option<&'a [u8]> {
    let (start, rest) = text.split_at_checked(prefix.len())?;
    start.eq_ignore_ascii_case(prefix).then_some(rest)
}

fn parse_header(line: &[u8]) -> Result<(&[u8], &[u8]), u16> {
    let name_len = line
        .iter()
        .position(|&byte| !is_token(byte))
        .unwrap_or(line.len());
    if name_len == 0 || line.get(name_len) != Some(&b':') {
        return Err(400);
    }
    let value = &line[name_len + 1..];
    if !is_header_value(value) {
        return Err(400);
    }
    Ok((&line[..name_len], value.trim_ascii()))
}

fn parse_content_length(value: &[u8]) -> Result<usize, u16> {
    if value.is_empty() || !value.iter().all(u8::is_ascii_digit) {
        return Err(400);
    }
    let length = value.iter().fold(0usize, |total, digit| {
        total
            .saturating_mul(10)
            .saturating_add((digit - b'0') as usize)
    });
    if length > MAX_BODY {
        Err(413)
    } else {
        Ok(length)
    }
}

pub fn is_token(byte: u8) -> bool {
    const TOKEN: [bool; 256] = {
        let mut table = [false; 256];
        let mut byte = 0;
        while byte < 128 {
            table[byte] = (byte as u8).is_ascii_alphanumeric();
            byte += 1;
        }
        let symbols = b"!#$%&'*+-.^_`|~";
        let mut index = 0;
        while index < symbols.len() {
            table[symbols[index] as usize] = true;
            index += 1;
        }
        table
    };
    TOKEN[byte as usize]
}

pub fn is_header_value(value: &[u8]) -> bool {
    // No early exit, so the compiler can vectorize it.
    value.iter().fold(true, |valid, &byte| {
        valid & ((byte >= b' ' && byte != 0x7f) | (byte == b'\t'))
    })
}

/// Appends the percent-decoded `encoded` to `text`. Invalid UTF-8 becomes U+FFFD, as in
/// Python's `unquote`.
pub fn unquote(encoded: &[u8], plus_is_space: bool, scratch: &mut Vec<u8>, text: &mut String) {
    scratch.clear();
    let plus = if plus_is_space { b'+' } else { b'%' };
    let mut rest = encoded;
    while let Some(index) = memchr2(b'%', plus, rest) {
        scratch.extend_from_slice(&rest[..index]);
        rest = &rest[index..];
        if let [b'%', high, low, after @ ..] = rest
            && let (Some(high), Some(low)) = (hex_digit(*high), hex_digit(*low))
        {
            scratch.push(high << 4 | low);
            rest = after;
        } else {
            scratch.push(if rest[0] == b'+' { b' ' } else { b'%' });
            rest = &rest[1..];
        }
    }
    scratch.extend_from_slice(rest);

    for chunk in scratch.utf8_chunks() {
        text.push_str(chunk.valid());
        if !chunk.invalid().is_empty() {
            text.push(char::REPLACEMENT_CHARACTER);
        }
    }
}

fn hex_digit(byte: u8) -> Option<u8> {
    (byte as char).to_digit(16).map(|digit| digit as u8)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn complete(input: &[u8]) -> Request<'_> {
        parse(input).unwrap().unwrap()
    }

    fn with_headers(headers: &str) -> Vec<u8> {
        format!("POST / HTTP/1.1\r\nHost: a\r\n{headers}\r\n").into_bytes()
    }

    #[test]
    fn parses_a_request() {
        let input = b"POST /users/1?x=/y HTTP/1.1\r\nHost: a\r\ncontent-LENGTH: 12\r\n\r\nbody";
        let expected = Request {
            method: Method::Post,
            path: b"/users/1",
            query: b"x=/y",
            headers: b"Host: a\r\ncontent-LENGTH: 12\r\n\r\n",
            head_len: input.len() - 4,
            body_len: 12,
            is_json: false,
            http10: false,
            keep_alive: true,
            expect_continue: false,
        };
        assert_eq!(complete(input), expected);
    }

    #[test]
    fn every_prefix_is_incomplete() {
        let input = b"\r\nGET / HTTP/1.1\r\nHost: a\r\nConnection: close\r\n\r\n";
        for end in 0..input.len() {
            assert_eq!(parse(&input[..end]), Ok(None), "prefix of {end} bytes");
        }
        assert_eq!(complete(input).head_len, input.len());
    }

    #[test]
    fn keep_alive_depends_on_version_and_connection_header() {
        let cases = [
            ("HTTP/1.1", "", true),
            ("HTTP/1.1", "Connection: foo, Close\r\n", false),
            (
                "HTTP/1.1",
                "Connection: keep-alive\r\nConnection: close\r\n",
                false,
            ),
            ("HTTP/1.0", "", false),
            ("HTTP/1.0", "Connection: Keep-Alive\r\n", true),
        ];
        for (version, header, expected) in cases {
            let input = format!("GET / {version}\r\nHost: a\r\n{header}\r\n");
            assert_eq!(complete(input.as_bytes()).keep_alive, expected, "{input}");
        }
    }

    #[test]
    fn last_content_type_wins() {
        let cases = [
            ("Content-Type: text/plain; application/json\r\n", true),
            ("content-type: Application/JSON\r\n", false),
            (
                "content-type: application/json\r\ncontent-type: a\r\n",
                false,
            ),
        ];
        for (headers, expected) in cases {
            assert_eq!(complete(&with_headers(headers)).is_json, expected);
        }
    }

    #[test]
    fn rejects_bad_request_lines() {
        let cases = [
            ("GET /", 400),
            ("GET  / HTTP/1.1", 400),
            (" GET / HTTP/1.1", 400),
            ("GET / HTTP/1.1 ", 400),
            ("G(T / HTTP/1.1", 400),
            ("GET /\t HTTP/1.1", 400),
            ("GET /\u{e9} HTTP/1.1", 400),
            ("GET users HTTP/1.1", 400),
            ("CONNECT a:80 HTTP/1.1", 400),
            ("GET / http/1.1", 400),
            ("PRI * HTTP/2.0", 505),
        ];
        for (line, status) in cases {
            let input = format!("{line}\r\nHost: a\r\n\r\n");
            assert_eq!(parse(input.as_bytes()), Err(status), "{line}");
        }
    }

    #[test]
    fn rejects_bad_headers() {
        let cases = [
            ("Content-Length: 1\r\nContent-Length: 1\r\n", 400),
            ("Content-Length: 1, 1\r\n", 400),
            ("Content-Length: +1\r\n", 400),
            ("Content-Length: -1\r\n", 400),
            ("Content-Length:\r\n", 400),
            ("Content-Length : 1\r\n", 400),
            ("Content-Length: 1048577\r\n", 413),
            ("Content-Length: 99999999999999999999999999\r\n", 413),
            ("Transfer-Encoding: chunked\r\n", 501),
            ("Content-Length: 1\r\nTransfer-Encoding: chunked\r\n", 501),
            ("Host: b\r\n", 400),
            ("X: a\r\n folded\r\n", 400),
            ("X: a\rb\r\n", 400),
            ("X: a\0b\r\n", 400),
            ("X: a\nY: b\r\n", 400),
            ("no colon\r\n", 400),
            (": empty\r\n", 400),
        ];
        for (headers, status) in cases {
            assert_eq!(parse(&with_headers(headers)), Err(status), "{headers:?}");
        }
    }

    #[test]
    fn host_is_required_only_in_http11() {
        assert_eq!(parse(b"GET / HTTP/1.1\r\n\r\n"), Err(400));
        assert!(complete(b"GET / HTTP/1.0\r\n\r\n").http10);
    }

    #[test]
    fn limits_the_head() {
        let mut input = b"GET / HTTP/1.1\r\nHost: a\r\nX: ".to_vec();
        input.resize(MAX_HEAD - 1, b'a');
        assert_eq!(parse(&input), Ok(None));
        input.push(b'a');
        assert_eq!(parse(&input), Err(431));
    }

    #[test]
    fn accepts_absolute_targets() {
        let cases = [
            ("http://a.b/users?x", "/users", "x"),
            ("HTTPS://a.b", "/", ""),
            ("http://a.b?x=/y?z", "/", "x=/y?z"),
        ];
        for (target, path, query) in cases {
            assert_eq!(
                parse_target(target.as_bytes()),
                Ok((path.as_bytes(), query.as_bytes())),
                "{target}"
            );
        }
    }

    #[test]
    fn decodes_paths() {
        let cases: [(&[u8], &str); 8] = [
            (b"/plain", "/plain"),
            (b"/a%20b%2Fc", "/a b/c"),
            (b"/%C3%a9", "/\u{e9}"),
            (b"/%zz%", "/%zz%"),
            (b"/%2525", "/%25"),
            (b"/%FFa", "/\u{fffd}a"),
            (b"/%E2%82a", "/\u{fffd}a"),
            (b"/%ED%A0%80", "/\u{fffd}\u{fffd}\u{fffd}"),
        ];
        for (path, expected) in cases {
            let mut text = String::new();
            unquote(path, false, &mut Vec::new(), &mut text);
            assert_eq!(text, expected);
        }
    }
}
