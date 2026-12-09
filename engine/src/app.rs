use std::ops::Range;

use crate::compiler::{Compiler, Handler};
use crate::database::{self, Argument, Query, Settings};
use crate::http::Method;
use crate::inputs::{Input, MAX_INPUTS};
use crate::ir;
use crate::response::Response;
use crate::router::{Match, Pattern, Router};

/// Everything known at startup. All workers share it.
pub struct App {
    pub router: Router,
    /// By the index that the router finds.
    pub routes: Vec<Route>,
    /// The queries of all routes.
    pub queries: Vec<Query>,
    /// What the handlers can return, by the index that they return.
    pub responses: Vec<Response>,
    pub not_found: Response,
    pub method_not_allowed: Response,
    /// Present when some route has queries.
    pub database: Option<Settings>,
}

pub struct Route {
    pub handler: Handler,
    pub inputs: Vec<Input>,
    pub queries: Range<usize>,
    pub reads_body: bool,
}

impl App {
    /// Compiles the handlers and checks their queries against the database.
    pub fn load(json: &str) -> Result<Self, String> {
        let mut app = App::from_ir(json)?;
        if !app.queries.is_empty() {
            app.database = Some(database::check(&mut app.queries)?);
        }
        Ok(app)
    }

    pub fn from_ir(json: &str) -> Result<Self, String> {
        let ir: ir::App =
            serde_json::from_str(json).map_err(|error| format!("invalid IR: {error}"))?;
        if ir.version != 4 {
            return Err(format!("unsupported IR version {}", ir.version));
        }

        let mut builder = Builder {
            compiler: Compiler::new()?,
            patterns: Vec::new(),
            inputs: Vec::new(),
            queries: Vec::new(),
            query_ranges: Vec::new(),
        };
        for route in ir.routes {
            let name = format!("{} {}", route.method, route.path);
            builder
                .add(&name, route)
                .map_err(|error| format!("{name}: {error}"))?;
        }
        builder.finish()
    }

    pub fn route(&self, found: Match) -> Option<&Route> {
        match found {
            Match::Route(index) => Some(&self.routes[index]),
            _ => None,
        }
    }
}

/// The parts of each route, until all handlers are compiled.
struct Builder {
    compiler: Compiler,
    patterns: Vec<(Method, Pattern)>,
    inputs: Vec<Vec<Input>>,
    queries: Vec<Query>,
    query_ranges: Vec<Range<usize>>,
}

impl Builder {
    fn add(&mut self, name: &str, route: ir::Route) -> Result<(), String> {
        let method = Method::from_bytes(route.method.as_bytes());
        if method == Method::Other {
            return Err("unsupported method".to_string());
        }
        let (pattern, param_names) = Pattern::new(&route.path)?;
        if route.inputs.len() > MAX_INPUTS {
            return Err(format!("more than {MAX_INPUTS} inputs"));
        }
        let inputs = route
            .inputs
            .into_iter()
            .map(|input| Input::new(input, &param_names))
            .collect::<Result<Vec<_>, _>>()?;
        self.compiler
            .add(&route.code, &param_names, inputs.len(), &route.queries)?;

        let first = self.queries.len();
        for query in route.queries {
            let args = query
                .args
                .into_iter()
                .map(|operand| argument(operand, &param_names, &inputs));
            self.queries.push(Query {
                id: self.queries.len(),
                route: name.to_string(),
                sql: query.sql,
                mode: query.mode,
                args: args.collect::<Result<_, _>>()?,
                types: Vec::new(),
            });
        }
        self.query_ranges.push(first..self.queries.len());
        self.patterns.push((method, pattern));
        self.inputs.push(inputs);
        Ok(())
    }

    fn finish(self) -> Result<App, String> {
        let (handlers, responses) = self.compiler.finish()?;
        let routes = handlers
            .into_iter()
            .zip(self.inputs)
            .zip(self.query_ranges)
            .map(|((handler, inputs), queries)| Route {
                handler,
                reads_body: inputs.iter().any(Input::reads_body),
                inputs,
                queries,
            })
            .collect();
        Ok(App {
            router: Router::new(self.patterns),
            routes,
            queries: self.queries,
            responses,
            not_found: Response::error(404),
            method_not_allowed: Response::error(405),
            database: None,
        })
    }
}

fn argument(
    operand: ir::Operand,
    param_names: &[&str],
    inputs: &[Input],
) -> Result<Argument, String> {
    match operand {
        ir::Operand::Lit(literal) => Ok(Argument::Lit(literal)),
        ir::Operand::Input(index) => inputs
            .get(index)
            .map(|input| Argument::Input(index, input.kind))
            .ok_or_else(|| format!("unknown input {index}")),
        ir::Operand::Param(name) => param_names
            .iter()
            .position(|known| *known == name)
            .map(Argument::Param)
            .ok_or_else(|| format!("unknown param {name:?}")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::compiler::Results;
    use crate::inputs::MAX_PARAMS;
    use crate::scalar::Scalar;
    use serde_json::{Value, json};

    const NOT_FOUND: &str = "NotFound";
    const NOT_ALLOWED: &str = "MethodNotAllowed";

    fn route(method: &str, path: &str, code: Value) -> Value {
        json!({"method": method, "path": path, "inputs": [], "queries": [], "code": code})
    }

    fn respond(body: Value) -> Value {
        json!({"return": {"status": 200, "headers": [], "body": body}})
    }

    fn lit(text: &str) -> Value {
        json!([respond(json!([{"lit": text}]))])
    }

    fn build(routes: Value) -> Result<App, String> {
        App::from_ir(&json!({"version": 4, "routes": routes}).to_string())
    }

    fn run(app: &App, method: Method, path: &str, results: &Results) -> String {
        let Match::Route(index) = app.router.find(method, path) else {
            return format!("{:?}", app.router.find(method, path));
        };
        let mut scalars = [Scalar::Null; _];
        app.router.capture(index, path, &mut scalars);
        let mut written = Vec::new();
        let response = (app.routes[index].handler)(&scalars, results, &mut written);
        let response = &app.responses[response as usize];
        let body = response.body.as_deref().unwrap_or(&written);
        String::from_utf8(body.to_vec()).unwrap()
    }

    fn body(app: &App, method: Method, path: &str) -> String {
        run(app, method, path, &Results::default())
    }

    #[test]
    fn first_registered_route_wins() {
        let app = build(json!([
            route("GET", "/{a}", json!([respond(json!([{"param": "a"}]))])),
            route("GET", "/x", lit("1")),
            route("POST", "/x", lit("2")),
            route("GET", "/{b}", lit("3")),
        ]))
        .unwrap();
        assert_eq!(body(&app, Method::Get, "/x"), "\"x\"");
        assert_eq!(body(&app, Method::Post, "/x"), "2");
        assert_eq!(body(&app, Method::Get, "/y"), "\"y\"");
        assert_eq!(body(&app, Method::Post, "/y"), NOT_ALLOWED);
    }

    #[test]
    fn missing_routes() {
        let app = build(json!([route("GET", "/x", lit("0"))])).unwrap();
        assert_eq!(body(&app, Method::Get, "/nope"), NOT_FOUND);
        assert_eq!(body(&app, Method::Head, "/x"), NOT_ALLOWED);
        assert_eq!(body(&app, Method::Other, "/x"), NOT_ALLOWED);
    }

    #[test]
    fn runs_compiled_code() {
        let (a, b) = (json!({"param": "a"}), json!({"param": "b"}));
        let app = build(json!([route("GET", "/{a}/{b}", json!([
            {"if": {"left": a, "op": "==", "right": b, "then": lit("same")}},
            {"if": {"left": a, "op": "!=", "right": {"lit": "x"}, "then": [
                {"if": {"left": {"lit": "\u{e9}"}, "op": "==", "right": b, "then": lit("nested")}},
            ]}},
            respond(json!([{"lit": "["}, b, {"lit": ", "}, a, {"lit": "]"}])),
        ]))]))
        .unwrap();
        assert_eq!(body(&app, Method::Get, "/1/1"), "same");
        assert_eq!(body(&app, Method::Get, "/1/\u{e9}"), "nested");
        assert_eq!(body(&app, Method::Get, "/x/\u{e9}"), r#"["\u00e9", "x"]"#);
        assert_eq!(body(&app, Method::Get, "/1/2"), r#"["2", "1"]"#);
    }

    #[test]
    fn compiled_code_receives_query_results() {
        let query = |mode| json!({"sql": "", "mode": mode, "args": []});
        let mut route = route(
            "GET",
            "/",
            json!([
                {"if": {"is_none": {"query": 0}, "negate": false, "then": lit("none")}},
                {"if": {"is_none": {"query": 1}, "negate": true, "then": [respond(json!([{"query": 0}, {"query": 2}]))]}},
                respond(json!([{"query": 2}])),
            ]),
        );
        route["queries"] = json!([query("one"), query("one"), query("all")]);
        let app = build(json!([route])).unwrap();

        let cases = [
            (["null", "{}", "[]"], "none"),
            (["{}", "{}", "[]"], "{}[]"),
            (["{}", "null", "[]"], "{}"),
            (["{}", "null", "[{}]"], "[{}]"),
        ];
        for (texts, expected) in cases {
            let mut results = Results::default();
            for (result, text) in results.iter_mut().zip(texts) {
                *result = text.into();
            }
            assert_eq!(run(&app, Method::Get, "/", &results), expected, "{texts:?}");
        }
    }

    #[test]
    fn rejects_bad_queries() {
        let one = json!({"sql": "", "mode": "one", "args": []});
        let all = json!({"sql": "", "mode": "all", "args": []});
        let unknown = json!({"sql": "", "mode": "one", "args": [{"param": "x"}]});
        let is_none =
            json!([{"if": {"is_none": {"query": 0}, "negate": false, "then": []}}, lit("")[0]]);
        let cases = [
            (json!([unknown]), lit(""), "unknown param"),
            (json!([]), is_none.clone(), "unknown query"),
            (json!([all]), is_none, "never None"),
            (
                json!([one]),
                json!([respond(json!([{"query": 1}]))]),
                "unknown query",
            ),
            (json!(vec![one; 17]), lit(""), "more than 16 queries"),
        ];
        for (queries, code, expected) in cases {
            let mut route = route("GET", "/", code);
            route["queries"] = queries;
            let error = build(json!([route])).err().unwrap();
            assert!(error.contains(expected), "{error}");
        }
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
            (route("GET", "/", bad_op), "invalid IR"),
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
        assert!(App::from_ir("{").is_err());
        assert!(App::from_ir(r#"{"version": 3, "routes": []}"#).is_err());
    }
}
