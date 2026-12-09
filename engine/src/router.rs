use memchr::memchr;
use rustc_hash::FxHashMap;

use crate::http::Method;
use crate::inputs::{MAX_PARAMS, Scalars};
use crate::scalar::Scalar;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Match {
    /// The index of the route.
    Route(usize),
    NotFound,
    MethodNotAllowed,
}

pub struct Router {
    routes: Vec<(Method, Pattern)>,
    /// Paths without parameters, with the match for each method worked out at startup.
    exact: FxHashMap<String, [Match; Method::ALL.len()]>,
    /// Indexes of routes with parameters, in registration order.
    dynamic: Vec<usize>,
}

impl Router {
    pub fn new(routes: Vec<(Method, Pattern)>) -> Self {
        let mut router = Router {
            dynamic: (0..routes.len()).collect(),
            routes,
            exact: FxHashMap::default(),
        };
        router.exact = router
            .routes
            .iter()
            .filter_map(|(_, pattern)| pattern.as_exact())
            .map(|path| {
                let matches = Method::ALL.map(|method| router.scan(method, path));
                (path.to_string(), matches)
            })
            .collect();
        router
            .dynamic
            .retain(|&index| router.routes[index].1.as_exact().is_none());
        router
    }

    pub fn find(&self, method: Method, path: &str) -> Match {
        match self.exact.get(path) {
            Some(by_method) => by_method[method as usize],
            None => self.scan(method, path),
        }
    }

    /// Writes the path params of the route that was found.
    pub fn capture<'a>(&self, route: usize, path: &'a str, scalars: &mut Scalars<'a>) {
        let (_, pattern) = &self.routes[route];
        pattern.matches(path, |index, value| scalars[index] = Scalar::Text(value));
    }

    fn scan(&self, method: Method, path: &str) -> Match {
        let mut missing = Match::NotFound;
        for &index in &self.dynamic {
            let (route_method, pattern) = &self.routes[index];
            if pattern.matches(path, |_, _| {}) {
                if *route_method == method {
                    return Match::Route(index);
                }
                missing = Match::MethodNotAllowed;
            }
        }
        missing
    }
}

/// The text around each `{name}` segment: `/a/{x}/b` is `["/a/", "/b"]`.
pub struct Pattern {
    literals: Vec<String>,
}

impl Pattern {
    pub fn new(path: &str) -> Result<(Self, Vec<&str>), String> {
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

    /// Calls `capture` with the index and value of each param.
    fn matches<'a>(&self, path: &'a str, mut capture: impl FnMut(usize, &'a str)) -> bool {
        let Some(mut rest) = path.strip_prefix(self.literals[0].as_str()) else {
            return false;
        };
        for (index, literal) in self.literals[1..].iter().enumerate() {
            let end = memchr(b'/', rest.as_bytes()).unwrap_or(rest.len());
            let (value, after) = rest.split_at(end);
            let Some(after) = after.strip_prefix(literal.as_str()) else {
                return false;
            };
            if value.is_empty() {
                return false;
            }
            capture(index, value);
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
            let mut captured = Vec::new();
            let found = compiled.matches(path, |_, value| captured.push(value));
            assert_eq!(found.then_some(captured), expected, "{pattern} {path}");
            assert_eq!(names.len(), compiled.literals.len() - 1);
        }
    }
}
