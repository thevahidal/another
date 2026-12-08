use memchr::memchr;
use rustc_hash::FxHashMap;

use crate::compiler::{Compiler, Handler, MAX_PARAMS, Params};
use crate::http::Method;
use crate::ir;
use crate::response::Response;

struct Route {
    method: Method,
    pattern: Pattern,
    handler: Handler,
}

pub struct Router {
    routes: Vec<Route>,
    responses: Vec<Response>,
    not_found: Response,
    method_not_allowed: Response,
    /// Paths without parameters, with the match for each method worked out at startup.
    exact: FxHashMap<String, [Match; Method::ALL.len()]>,
    /// Indexes of routes with parameters, in registration order.
    dynamic: Vec<usize>,
}

#[derive(Clone, Copy)]
enum Match {
    Route(usize),
    NotFound,
    MethodNotAllowed,
}

impl Router {
    pub fn from_ir(json: &str) -> Result<Self, String> {
        let app: ir::App =
            serde_json::from_str(json).map_err(|error| format!("invalid IR: {error}"))?;
        if app.version != 2 {
            return Err(format!("unsupported IR version {}", app.version));
        }

        let mut compiler = Compiler::new()?;
        let mut patterns = Vec::new();
        for ir::Route { method, path, code } in &app.routes {
            let pattern = add_route(&mut compiler, method, path, code)
                .map_err(|error| format!("{method} {path}: {error}"))?;
            patterns.push(pattern);
        }
        let (handlers, responses) = compiler.finish()?;

        let routes: Vec<Route> = patterns
            .into_iter()
            .zip(handlers)
            .map(|((method, pattern), handler)| Route {
                method,
                pattern,
                handler,
            })
            .collect();

        let mut router = Router {
            dynamic: (0..routes.len()).collect(),
            routes,
            responses,
            not_found: Response::error(404),
            method_not_allowed: Response::error(405),
            exact: FxHashMap::default(),
        };
        router.exact = router
            .routes
            .iter()
            .filter_map(|route| route.pattern.as_exact())
            .map(|path| {
                let matches = Method::ALL.map(|method| router.scan(method, path, &mut [""; _]));
                (path.to_string(), matches)
            })
            .collect();
        router
            .dynamic
            .retain(|&index| router.routes[index].pattern.as_exact().is_none());
        Ok(router)
    }

    /// Runs the handler for a request, which writes to `body` unless the response has its own.
    pub fn handle(&self, method: Method, path: &str, body: &mut Vec<u8>) -> &Response {
        let mut params = [""; MAX_PARAMS];
        let found = match self.exact.get(path) {
            Some(by_method) => {
                let found = by_method[method as usize];
                // An earlier route with parameters can win over an exact one.
                if let Match::Route(index) = found {
                    self.routes[index].pattern.matches(path, &mut params);
                }
                found
            }
            None => self.scan(method, path, &mut params),
        };
        match found {
            Match::Route(index) => {
                let response = (self.routes[index].handler)(&params, body);
                &self.responses[response as usize]
            }
            Match::NotFound => &self.not_found,
            Match::MethodNotAllowed => &self.method_not_allowed,
        }
    }

    fn scan<'a>(&self, method: Method, path: &'a str, params: &mut Params<'a>) -> Match {
        let mut missing = Match::NotFound;
        for &index in &self.dynamic {
            let route = &self.routes[index];
            if route.pattern.matches(path, params) {
                if route.method == method {
                    return Match::Route(index);
                }
                missing = Match::MethodNotAllowed;
            }
        }
        missing
    }
}

fn add_route(
    compiler: &mut Compiler,
    method: &str,
    path: &str,
    code: &[ir::Statement],
) -> Result<(Method, Pattern), String> {
    let method = Method::from_bytes(method.as_bytes());
    if method == Method::Other {
        return Err("unsupported method".to_string());
    }
    let (pattern, param_names) = Pattern::new(path)?;
    compiler.add(code, &param_names)?;
    Ok((method, pattern))
}

/// The text around each `{name}` segment: `/a/{x}/b` is `["/a/", "/b"]`.
struct Pattern {
    literals: Vec<String>,
}

impl Pattern {
    fn new(path: &str) -> Result<(Self, Vec<&str>), String> {
        if !path.starts_with('/') {
            return Err("the path must start with '/'".to_string());
        }

        let mut literals = vec![String::new()];
        let mut names = Vec::new();
        for segment in path[1..].split('/') {
            let literal = literals.last_mut().expect("there is always a literal");
            literal.push('/');
            if !segment.contains(['{', '}']) {
                literal.push_str(segment);
                continue;
            }
            let name = param_name(segment)
                .ok_or_else(|| format!("{segment:?} must be a whole segment like '{{name}}'"))?;
            if names.contains(&name) {
                return Err(format!("duplicate param {name:?}"));
            }
            names.push(name);
            literals.push(String::new());
        }
        if names.len() > MAX_PARAMS {
            return Err(format!("more than {MAX_PARAMS} params"));
        }
        Ok((Pattern { literals }, names))
    }

    fn as_exact(&self) -> Option<&str> {
        match &self.literals[..] {
            [path] => Some(path),
            _ => None,
        }
    }

    fn matches<'a>(&self, path: &'a str, params: &mut Params<'a>) -> bool {
        let Some(mut rest) = path.strip_prefix(self.literals[0].as_str()) else {
            return false;
        };
        for (param, literal) in params.iter_mut().zip(&self.literals[1..]) {
            let end = memchr(b'/', rest.as_bytes()).unwrap_or(rest.len());
            let (value, after) = rest.split_at(end);
            let Some(after) = after.strip_prefix(literal.as_str()) else {
                return false;
            };
            if value.is_empty() {
                return false;
            }
            *param = value;
            rest = after;
        }
        rest.is_empty()
    }
}

fn param_name(segment: &str) -> Option<&str> {
    let name = segment.strip_prefix('{')?.strip_suffix('}')?;
    let is_name = !name.is_empty() && name.chars().all(|c| c.is_alphanumeric() || c == '_');
    is_name.then_some(name)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};

    const NOT_FOUND: &str = r#"{"error": "Not Found"}"#;
    const NOT_ALLOWED: &str = r#"{"error": "Method Not Allowed"}"#;

    fn route(method: &str, path: &str, code: Value) -> Value {
        json!({"method": method, "path": path, "code": code})
    }

    fn respond(body: Value) -> Value {
        json!({"return": {"status": 200, "headers": [], "body": body}})
    }

    fn lit(text: &str) -> Value {
        json!([respond(json!([{"lit": text}]))])
    }

    fn build(routes: Value) -> Result<Router, String> {
        Router::from_ir(&json!({"version": 2, "routes": routes}).to_string())
    }

    fn body(router: &Router, method: Method, path: &str) -> String {
        let mut written = Vec::new();
        let response = router.handle(method, path, &mut written);
        let body = response.body.as_deref().unwrap_or(&written);
        String::from_utf8(body.to_vec()).unwrap()
    }

    #[test]
    fn patterns_capture_whole_segments() {
        let cases = [
            ("/users/{id}", "/users/42", Some(vec!["42"])),
            ("/users/{id}", "/users/", None),
            ("/users/{id}", "/users/42/", None),
            ("/users/{id}", "/users/4/2", None),
            (
                "/{a}/posts/{b}",
                "/\u{e9}/posts/9",
                Some(vec!["\u{e9}", "9"]),
            ),
            ("/{a}/posts/{b}", "/7/posts", None),
            ("/{a}/{b}/", "/x/y/", Some(vec!["x", "y"])),
            ("/{a}/{b}/", "//y/", None),
            ("/a", "/ab", None),
            ("/", "/", Some(vec![])),
        ];
        for (pattern, path, expected) in cases {
            let (compiled, names) = Pattern::new(pattern).unwrap();
            let mut params = [""; MAX_PARAMS];
            let found = compiled.matches(path, &mut params);
            let captured = found.then(|| params[..names.len()].to_vec());
            assert_eq!(captured, expected, "{pattern} {path}");
        }
    }

    #[test]
    fn first_registered_route_wins() {
        let router = build(json!([
            route("GET", "/{a}", json!([respond(json!([{"param": "a"}]))])),
            route("GET", "/x", lit("1")),
            route("POST", "/x", lit("2")),
            route("GET", "/{b}", lit("3")),
        ]))
        .unwrap();
        assert_eq!(body(&router, Method::Get, "/x"), "\"x\"");
        assert_eq!(body(&router, Method::Post, "/x"), "2");
        assert_eq!(body(&router, Method::Get, "/y"), "\"y\"");
        assert_eq!(body(&router, Method::Post, "/y"), NOT_ALLOWED);
    }

    #[test]
    fn missing_routes() {
        let router = build(json!([route("GET", "/x", lit("0"))])).unwrap();
        assert_eq!(body(&router, Method::Get, "/nope"), NOT_FOUND);
        assert_eq!(body(&router, Method::Head, "/x"), NOT_ALLOWED);
        assert_eq!(body(&router, Method::Other, "/x"), NOT_ALLOWED);
    }

    #[test]
    fn runs_compiled_code() {
        let (a, b) = (json!({"param": "a"}), json!({"param": "b"}));
        let router = build(json!([route("GET", "/{a}/{b}", json!([
            {"if": {"left": a, "op": "==", "right": b, "then": lit("same")}},
            {"if": {"left": a, "op": "!=", "right": {"lit": "x"}, "then": [
                {"if": {"left": {"lit": "\u{e9}"}, "op": "==", "right": b, "then": lit("nested")}},
            ]}},
            respond(json!([{"lit": "["}, b, {"lit": ", "}, a, {"lit": "]"}])),
        ]))]))
        .unwrap();
        assert_eq!(body(&router, Method::Get, "/1/1"), "same");
        assert_eq!(body(&router, Method::Get, "/1/\u{e9}"), "nested");
        assert_eq!(
            body(&router, Method::Get, "/x/\u{e9}"),
            r#"["\u00e9", "x"]"#
        );
        assert_eq!(body(&router, Method::Get, "/1/2"), r#"["2", "1"]"#);
    }

    #[test]
    fn rejects_bad_ir() {
        let param = |name| json!([respond(json!([{"param": name}]))]);
        let no_return = json!([{"if": {"left": {"lit": ""}, "op": "==", "right": {"lit": ""}, "then": lit("")}}]);
        let bad_op = json!([{"if": {"left": {"lit": ""}, "op": "<", "right": {"lit": ""}, "then": []}}, lit("")[0]]);
        let no_content =
            json!([{"return": {"status": 204, "headers": [], "body": [{"param": "b"}]}}]);
        let many: String = (0..=MAX_PARAMS).map(|i| format!("/{{p{i}}}")).collect();
        let cases = [
            (route("GET", "/{a}", param("b")), "unknown param"),
            (route("GET", "/{a}", no_content), "unknown param"),
            (route("GET", "/", json!([])), "must end in a return"),
            (route("GET", "/", no_return), "must end in a return"),
            (
                route("GET", "/", json!([lit("")[0], lit("")[0]])),
                "after a return",
            ),
            (route("GET", "/", bad_op), "unknown variant"),
            (route("BREW", "/", lit("")), "unsupported method"),
            (route("GET", "x", lit("")), "must start with"),
            (route("GET", "/{a}.json", lit("")), "whole segment"),
            (route("GET", "/{a}/{a}", lit("")), "duplicate param"),
            (route("GET", &many, lit("")), "more than 16 params"),
        ];
        for (route, expected) in cases {
            let error = build(json!([route])).err().unwrap();
            assert!(error.contains(expected), "{error}");
        }
        assert!(Router::from_ir("{").is_err());
        assert!(Router::from_ir(r#"{"version": 1, "routes": []}"#).is_err());
    }
}
