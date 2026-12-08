use crate::clock::Date;
use crate::http::{is_header_value, is_token};

const SERVER_HEADERS: [&str; 4] = ["connection", "content-length", "date", "transfer-encoding"];

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Connection {
    Default,
    KeepAlive,
    Close,
}

/// A response built at startup, where only the date and connection headers vary.
pub struct Response {
    head: Box<[u8]>,
    pub body: Box<[u8]>,
}

impl Response {
    pub fn new(status: u16, headers: &[(String, String)], body: &str) -> Result<Self, String> {
        if !(200..=999).contains(&status) {
            return Err(format!("invalid response status {status}"));
        }

        let mut head = format!("HTTP/1.1 {status} {}\r\n", reason(status));
        for (name, value) in headers {
            if name.is_empty() || !name.bytes().all(is_token) || !is_header_value(value.as_bytes())
            {
                return Err(format!("invalid response header {name:?}: {value:?}"));
            }
            if SERVER_HEADERS
                .iter()
                .any(|reserved| name.eq_ignore_ascii_case(reserved))
            {
                return Err(format!("response header {name:?} is set by the server"));
            }
            head += &format!("{name}: {value}\r\n");
        }

        // These statuses never have a body, so sending one would corrupt keep-alive.
        let body = if matches!(status, 204 | 205 | 304) {
            ""
        } else {
            body
        };
        if !matches!(status, 204 | 304) {
            head += &format!("content-length: {}\r\n", body.len());
        }
        head += "date: ";

        Ok(Response {
            head: head.into_bytes().into(),
            body: body.as_bytes().into(),
        })
    }

    pub fn error(status: u16) -> Self {
        let headers = [("content-type".to_string(), "application/json".to_string())];
        let body = format!("{{\"error\": \"{}\"}}", reason(status));
        Response::new(status, &headers, &body).expect("error responses are valid")
    }

    pub fn write_head(&self, output: &mut Vec<u8>, date: &Date, connection: Connection) {
        output.extend_from_slice(&self.head);
        output.extend_from_slice(date);
        output.extend_from_slice(match connection {
            Connection::Default => b"\r\n\r\n",
            Connection::KeepAlive => b"\r\nconnection: keep-alive\r\n\r\n",
            Connection::Close => b"\r\nconnection: close\r\n\r\n",
        });
    }
}

fn reason(status: u16) -> &'static str {
    match status {
        200 => "OK",
        201 => "Created",
        202 => "Accepted",
        204 => "No Content",
        301 => "Moved Permanently",
        302 => "Found",
        303 => "See Other",
        304 => "Not Modified",
        307 => "Temporary Redirect",
        308 => "Permanent Redirect",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        409 => "Conflict",
        410 => "Gone",
        413 => "Content Too Large",
        422 => "Unprocessable Content",
        429 => "Too Many Requests",
        431 => "Request Header Fields Too Large",
        500 => "Internal Server Error",
        501 => "Not Implemented",
        502 => "Bad Gateway",
        503 => "Service Unavailable",
        505 => "HTTP Version Not Supported",
        _ => "",
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn header(name: &str, value: &str) -> [(String, String); 1] {
        [(name.to_string(), value.to_string())]
    }

    #[test]
    fn builds_the_head() {
        let response = Response::new(200, &header("x-a", "b"), "{}").unwrap();
        let mut output = Vec::new();
        response.write_head(&mut output, &[b'D'; 29], Connection::Close);
        let expected = format!(
            "HTTP/1.1 200 OK\r\nx-a: b\r\ncontent-length: 2\r\ndate: {}\r\nconnection: close\r\n\r\n",
            "D".repeat(29)
        );
        assert_eq!(output, expected.as_bytes());
    }

    #[test]
    fn no_content_has_no_body_or_length() {
        let response = Response::new(204, &[], "{}").unwrap();
        assert!(response.body.is_empty());
        assert_eq!(&*response.head, b"HTTP/1.1 204 No Content\r\ndate: ");
    }

    #[test]
    fn rejects_invalid_input() {
        assert!(Response::new(101, &[], "").is_err());
        assert!(Response::new(200, &header("bad name", "a"), "").is_err());
        assert!(Response::new(200, &header("x", "a\r\ny: b"), "").is_err());
        assert!(Response::new(200, &header("Content-Length", "5"), "").is_err());
    }
}
