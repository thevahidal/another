use memchr::memchr;
use rustc_hash::FxHashMap;
use serde::Deserialize;

use crate::http::Method;
use crate::response::Response;

#[derive(Deserialize)]
struct Ir {
    version: u32,
    routes: Vec<IrRoute>,
}

#[derive(Deserialize)]
struct IrRoute {
    method: String,
    path: String,
    response: IrResponse,
}

#[derive(Deserialize)]
struct IrResponse {
    status: u16,
    headers: Vec<(String, String)>,
    body: String,
}

const NOT_FOUND: usize = 0;
const METHOD_NOT_ALLOWED: usize = 1;

struct Route {
    method: Method,
    pattern: Pattern,
    response: usize,
}

pub struct Router {
    responses: Vec<Response>,
    /// Paths without parameters, with the response for each method worked out at startup.
    exact: FxHashMap<Vec<u8>, [usize; Method::ALL.len()]>,
    /// Routes with parameters, in registration order.
    dynamic: Vec<Route>,
}

impl Router {
    pub fn from_ir(json: &str) -> Result<Self, String> {
        let ir: Ir = serde_json::from_str(json).map_err(|error| format!("invalid IR: {error}"))?;
        if ir.version != 1 {
            return Err(format!("unsupported IR version {}", ir.version));
        }

        let mut responses = vec![Response::error(404), Response::error(405)];
        let mut routes = Vec::new();
        for IrRoute {
            method,
            path,
            response,
        } in ir.routes
        {
            let name = format!("{method} {path}");
            let method = Method::from_bytes(method.as_bytes());
            if method == Method::Other {
                return Err(format!("{name}: unsupported method"));
            }
            routes.push(Route {
                method,
                pattern: Pattern::new(&path),
                response: responses.len(),
            });
            responses.push(
                Response::new(response.status, &response.headers, &response.body)
                    .map_err(|error| format!("{name}: {error}"))?,
            );
        }

        let exact = routes
            .iter()
            .filter_map(|route| route.pattern.as_exact())
            .map(|path| {
                (
                    path.to_vec(),
                    Method::ALL.map(|method| first_match(&routes, method, path)),
                )
            })
            .collect();
        routes.retain(|route| route.pattern.as_exact().is_none());

        Ok(Router {
            responses,
            exact,
            dynamic: routes,
        })
    }

    pub fn find(&self, method: Method, path: &[u8]) -> &Response {
        let index = match self.exact.get(path) {
            Some(by_method) => by_method[method as usize],
            None => first_match(&self.dynamic, method, path),
        };
        &self.responses[index]
    }
}

fn first_match(routes: &[Route], method: Method, path: &[u8]) -> usize {
    let mut missing = NOT_FOUND;
    for route in routes {
        if route.pattern.matches(path) {
            if route.method == method {
                return route.response;
            }
            missing = METHOD_NOT_ALLOWED;
        }
    }
    missing
}

/// The literal text around each `{name}`: `/a/{x}/b` is `["/a/", "/b"]`.
struct Pattern {
    literals: Vec<Vec<u8>>,
}

impl Pattern {
    fn new(path: &str) -> Self {
        let mut literals = vec![];
        let mut literal = String::new();
        let mut rest = path;
        while let Some(character) = rest.chars().next() {
            if let Some(after) = strip_parameter(rest) {
                literals.push(std::mem::take(&mut literal).into_bytes());
                rest = after;
            } else {
                literal.push(character);
                rest = &rest[character.len_utf8()..];
            }
        }
        literals.push(literal.into_bytes());
        Pattern { literals }
    }

    fn as_exact(&self) -> Option<&[u8]> {
        match &self.literals[..] {
            [path] => Some(path),
            _ => None,
        }
    }

    fn matches(&self, path: &[u8]) -> bool {
        let [first, middle @ .., last] = &self.literals[..] else {
            return self.literals[0] == path;
        };
        let Some(mut rest) = path.strip_prefix(&first[..]) else {
            return false;
        };

        // The shortest parameter is always safe: the next one can take the remainder.
        for literal in middle {
            let segment_end = memchr(b'/', rest).unwrap_or(rest.len());
            let Some(end) = (1..=segment_end)
                .find(|&end| is_character_start(rest, end) && rest[end..].starts_with(literal))
            else {
                return false;
            };
            rest = &rest[end + literal.len()..];
        }

        rest.strip_suffix(&last[..])
            .is_some_and(|parameter| !parameter.is_empty() && memchr(b'/', parameter).is_none())
    }
}

/// A parameter holds whole characters, so it cannot end inside a UTF-8 sequence.
fn is_character_start(text: &[u8], index: usize) -> bool {
    text.get(index).is_none_or(|byte| byte & 0xC0 != 0x80)
}

fn strip_parameter(text: &str) -> Option<&str> {
    let (name, after) = text.strip_prefix('{')?.split_once('}')?;
    let is_name = !name.is_empty() && name.chars().all(|c| c.is_alphanumeric() || c == '_');
    is_name.then_some(after)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn router(routes: &[(&str, &str)]) -> Router {
        let routes: Vec<_> = routes
            .iter()
            .enumerate()
            .map(|(index, (method, path))| {
                let response =
                    serde_json::json!({"status": 200, "headers": [], "body": index.to_string()});
                serde_json::json!({"method": method, "path": path, "response": response})
            })
            .collect();
        Router::from_ir(&serde_json::json!({"version": 1, "routes": routes}).to_string()).unwrap()
    }

    fn body(router: &Router, method: Method, path: &str) -> String {
        String::from_utf8(router.find(method, path.as_bytes()).body.to_vec()).unwrap()
    }

    const NOT_FOUND: &str = r#"{"error": "Not Found"}"#;
    const NOT_ALLOWED: &str = r#"{"error": "Method Not Allowed"}"#;

    #[test]
    fn patterns_match_like_the_python_router() {
        let cases = [
            ("/users/{id}", "/users/42", true),
            ("/users/{id}", "/users/", false),
            ("/users/{id}", "/users/42/", false),
            ("/users/{id}", "/users/4/2", false),
            ("/users/{id}/posts/{post}", "/users/7/posts/99", true),
            ("/users/{id}/posts/{post}", "/users/7/posts", false),
            ("/{name}.json", "/a.json.json", true),
            ("/{name}.json", "/.json", false),
            ("/{a}-{b}", "/x-y-z", true),
            ("/{a}-{b}", "/--", false),
            ("/{a}-{b}", "/---", true),
            ("/{a}-{b}", "/x/-y", false),
            ("/{a}{b}", "/xy", true),
            ("/{a}{b}", "/x", false),
            ("/{a}{b}", "/\u{e9}", false),
            ("/{a}{b}", "/\u{e9}x", true),
            ("/{a}a/{b}", "/aa/x", true),
            ("/{not-a-name}", "/{not-a-name}", true),
            ("/{not-a-name}", "/x", false),
            ("/{{id}}", "/{7}", true),
            ("/{}", "/{}", true),
        ];
        for (pattern, path, expected) in cases {
            assert_eq!(
                Pattern::new(pattern).matches(path.as_bytes()),
                expected,
                "{pattern} {path}"
            );
        }
    }

    #[test]
    fn first_registered_route_wins() {
        let router = router(&[
            ("GET", "/{a}"),
            ("GET", "/x"),
            ("POST", "/x"),
            ("GET", "/{b}"),
        ]);
        assert_eq!(body(&router, Method::Get, "/x"), "0");
        assert_eq!(body(&router, Method::Post, "/x"), "2");
        assert_eq!(body(&router, Method::Get, "/y"), "0");
        assert_eq!(body(&router, Method::Post, "/y"), NOT_ALLOWED);
    }

    #[test]
    fn missing_routes() {
        let router = router(&[("GET", "/x")]);
        assert_eq!(body(&router, Method::Get, "/nope"), NOT_FOUND);
        assert_eq!(body(&router, Method::Head, "/x"), NOT_ALLOWED);
        assert_eq!(body(&router, Method::Other, "/x"), NOT_ALLOWED);
    }

    #[test]
    fn rejects_bad_ir() {
        assert!(Router::from_ir("{").is_err());
        assert!(Router::from_ir(r#"{"version": 2, "routes": []}"#).is_err());
    }
}
