use std::ops::Range;

use crate::compiler::{Compiler, Handler};
use crate::data::Kind;
use crate::database::{self, Argument, Query, Row, Settings};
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
    pub name: String,
    pub handler: Handler,
    pub inputs: Vec<Input>,
    pub locals: usize,
    /// In `App::queries`.
    pub queries: Range<usize>,
    /// The rest are in `queries` too. The 0.4 ones run before the handler.
    pub legacy: Range<usize>,
    pub groups: Vec<Range<usize>>,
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
        if ir.version != 5 {
            return Err(format!("unsupported IR version {}", ir.version));
        }

        for dataclass in &ir.types {
            for (_, kind) in &dataclass.fields {
                kind.check(&ir.types)
                    .map_err(|error| format!("{}: {error}", dataclass.name))?;
            }
        }

        let mut builder = Builder {
            compiler: Compiler::new()?,
            patterns: Vec::new(),
            queries: Vec::new(),
            routes: Vec::new(),
        };
        for route in ir.routes {
            let name = format!("{} {}", route.method, route.path);
            builder
                .add(&name, route, &ir.types)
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
    queries: Vec<Query>,
    routes: Vec<RouteParts>,
}

/// What a route has besides its handler.
struct RouteParts {
    name: String,
    inputs: Vec<Input>,
    locals: usize,
    queries: Range<usize>,
    legacy: Range<usize>,
    groups: Vec<Range<usize>>,
}

impl Builder {
    fn add(&mut self, name: &str, route: ir::Route, types: &[ir::Dataclass]) -> Result<(), String> {
        let method = Method::from_bytes(route.method.as_bytes());
        if method == Method::Other {
            return Err("unsupported method".to_string());
        }
        let (pattern, param_names) = Pattern::new(&route.path)?;
        if route.inputs.len() > MAX_INPUTS {
            return Err(format!("more than {MAX_INPUTS} inputs"));
        }
        let groups = self.compiler.add(&route, types)?;
        let inputs = route
            .inputs
            .iter()
            .map(|input| Input::new(input.clone(), &param_names))
            .collect::<Result<Vec<_>, _>>()?;

        let first = self.queries.len();
        for query in &route.queries {
            let args = query.args.iter().map(|argument| {
                let kind = match argument {
                    ir::Argument::Input(index) => inputs.get(*index).map(|input| input.kind),
                    ir::Argument::Lit(_) => Some(Kind::Str),
                };
                check_argument(argument, kind, &inputs)
            });
            let args = args.collect::<Result<_, _>>()?;
            self.add_query(name, &query.sql, query.mode, Row::Json, args, None);
        }
        let legacy = 0..self.queries.len() - first;
        let mut group_ranges = Vec::new();
        for group in groups {
            let start = self.queries.len() - first;
            for fetch in group {
                let checked = Row::new(&fetch.row, types).and_then(|row| {
                    let missing = match &fetch.missing {
                        Some(missing) if !(400..600).contains(&missing.status) => {
                            return Err(format!("missing with status {}", missing.status));
                        }
                        Some(missing) => {
                            Some(Response::error_message(missing.status, &missing.message))
                        }
                        None => None,
                    };
                    let args = fetch.args.iter().map(|argument| {
                        let (kind, _) = argument
                            .kind
                            .scalar()
                            .ok_or("an argument must be str, int or bool")?;
                        Ok(Argument { value: None, kind })
                    });
                    Ok((row, args.collect::<Result<_, String>>()?, missing))
                });
                let (row, args, missing) =
                    checked.map_err(|error| format!("{}: {error}", fetch.at))?;
                self.add_query(&fetch.at, &fetch.sql, fetch.mode, row, args, missing);
            }
            group_ranges.push(start..self.queries.len() - first);
        }
        self.patterns.push((method, pattern));
        self.routes.push(RouteParts {
            name: name.to_string(),
            inputs,
            locals: route.locals,
            queries: first..self.queries.len(),
            legacy,
            groups: group_ranges,
        });
        Ok(())
    }

    fn add_query(
        &mut self,
        place: &str,
        sql: &str,
        mode: ir::Mode,
        row: Row,
        args: Vec<Argument>,
        missing: Option<Response>,
    ) {
        self.queries.push(Query {
            id: self.queries.len(),
            place: place.to_string(),
            sql: sql.to_string(),
            mode,
            row,
            args,
            missing,
            types: Vec::new(),
        });
    }

    fn finish(self) -> Result<App, String> {
        let (handlers, responses) = self.compiler.finish()?;
        let routes = handlers
            .into_iter()
            .zip(self.routes)
            .map(|(handler, parts)| Route {
                name: parts.name,
                handler,
                reads_body: parts.inputs.iter().any(Input::reads_body),
                inputs: parts.inputs,
                locals: parts.locals,
                queries: parts.queries,
                legacy: parts.legacy,
                groups: parts.groups,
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

fn check_argument(
    argument: &ir::Argument,
    kind: Option<Kind>,
    inputs: &[Input],
) -> Result<Argument, String> {
    if let ir::Argument::Input(index) = argument
        && *index >= inputs.len()
    {
        return Err(format!("unknown input {index}"));
    }
    let kind = kind.ok_or("an argument must be str, int or bool")?;
    Ok(Argument {
        value: Some(argument.clone()),
        kind,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::compiler::Results;
    use crate::data::Data;
    use crate::inputs::{self, MAX_PARAMS};
    use bumpalo::Bump;
    use serde_json::{Value, json};

    fn route(method: &str, path: &str, code: Value) -> Value {
        json!({"method": method, "path": path, "inputs": [], "code": code})
    }

    /// A route with `names` as path params and text inputs.
    fn text_route(path: &str, names: &[&str], code: Value) -> Value {
        let input = |name| json!({"in": "path", "name": name, "type": "str"});
        let mut route = route("GET", path, code);
        route["inputs"] = names.iter().map(input).collect();
        route
    }

    fn lit(value: impl Into<Value>) -> Value {
        json!([{"return": {"lit": value.into()}}])
    }

    fn when(condition: Value, then: Value, otherwise: Value) -> Value {
        json!({"if": {"condition": condition, "then": then, "else": otherwise}})
    }

    fn build(routes: Value) -> Result<App, String> {
        let types = json!([
            {"name": "Pair", "fields": [["a", "str"], ["\"b\"", {"optional": {"type": 1}}]]},
            {"name": "Empty", "fields": []},
        ]);
        App::from_ir(&json!({"version": 5, "types": types, "routes": routes}).to_string())
    }

    fn run(app: &App, method: Method, path: &str, results: &Results) -> String {
        let Match::Route(index) = app.router.find(method, path) else {
            return format!("{:?}", app.router.find(method, path));
        };
        let route = &app.routes[index];
        let mut params = [""; _];
        app.router.capture(index, path, &mut params);
        let (mut scratch, mut text) = Default::default();
        let mut scalars = [Data::Null; _];
        let inputs = &route.inputs;
        let read = inputs::read(
            inputs,
            &params,
            b"",
            None,
            &mut scratch,
            &mut text,
            &mut scalars,
        );
        assert!(read.is_ok());

        let mut written = Vec::new();
        let response = (route.handler)(
            &scalars,
            results,
            &mut written,
            &Bump::new(),
            &[None; _],
            [&Data::Null; 8].as_mut_ptr(),
            &mut Vec::new(),
            0,
        );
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
            text_route("/{a}", &["a"], json!([{"return": {"input": 0}}])),
            route("GET", "/x", lit(1)),
            route("POST", "/x", lit(2)),
            route("GET", "/{b}", lit(3)),
        ]))
        .unwrap();
        assert_eq!(body(&app, Method::Get, "/x"), "\"x\"");
        assert_eq!(body(&app, Method::Post, "/x"), "2");
        assert_eq!(body(&app, Method::Get, "/y"), "\"y\"");
        assert_eq!(body(&app, Method::Post, "/y"), "MethodNotAllowed");
    }

    #[test]
    fn missing_routes() {
        let app = build(json!([route("GET", "/x", lit(0))])).unwrap();
        assert_eq!(body(&app, Method::Get, "/nope"), "NotFound");
        assert_eq!(body(&app, Method::Head, "/x"), "MethodNotAllowed");
        assert_eq!(body(&app, Method::Other, "/x"), "MethodNotAllowed");
    }

    #[test]
    fn runs_branches() {
        let (a, b) = (json!({"input": 0}), json!({"input": 1}));
        let app = build(json!([text_route("/{a}/{b}", &["a", "b"], json!([
            when(json!({"==": [a, b]}), lit("same"), json!([])),
            when(
                json!({"not": {"!=": [a, {"lit": "x"}]}}),
                json!([when(json!({"==": [{"lit": "\u{e9}"}, b]}), lit("nested"), json!([]))]),
                json!([when(json!({"is_none": b}), lit("never"), json!([{"abort": {"status": 404, "message": "No"}}]))]),
            ),
            {"return": b},
        ]))]))
        .unwrap();
        assert_eq!(body(&app, Method::Get, "/1/1"), "\"same\"");
        assert_eq!(body(&app, Method::Get, "/x/\u{e9}"), "\"nested\"");
        assert_eq!(body(&app, Method::Get, "/x/2"), "\"2\"");
        assert_eq!(body(&app, Method::Get, "/1/2"), r#"{"error":"No"}"#);
    }

    #[test]
    fn writes_nested_values() {
        let empty = json!({"new": {"type": 1, "values": []}});
        let pair = |a, b| json!({"new": {"type": 0, "values": [a, b]}});
        let cases = [
            (
                pair(json!({"input": 0}), empty.clone()),
                r#"{"a":"x","\"b\"":{}}"#,
            ),
            (
                pair(
                    pair(json!({"lit": 1}), json!({"lit": null})),
                    json!({"input": 0}),
                ),
                r#"{"a":{"a":1,"\"b\"":null},"\"b\"":"x"}"#,
            ),
            (
                pair(json!({"lit": "\u{e9}"}), json!({"lit": true})),
                "{\"a\":\"\u{e9}\",\"\\\"b\\\"\":true}",
            ),
            (json!({"list": []}), "[]"),
            (
                json!({"list": [{"input": 0}, {"list": [{"lit": 1}]}, pair(json!({"lit": ""}), json!({"list": []}))]}),
                r#"["x",[1],{"a":"","\"b\"":[]}]"#,
            ),
            (
                json!({"list": [
                    {"==": [{"input": 0}, {"lit": "x"}]},
                    {"!=": [{"input": 0}, {"lit": "x"}]},
                    {"not": {"is_none": {"input": 0}}},
                    {"==": [{"not": {"lit": true}}, {"lit": false}]},
                ]}),
                "[true,false,true,true]",
            ),
            (json!({"is_none": {"lit": null}}), "true"),
            (json!({"lit": null}), "null"),
        ];
        for (value, expected) in cases {
            let app = build(json!([text_route(
                "/{a}",
                &["a"],
                json!([{"return": value}])
            )]))
            .unwrap();
            assert_eq!(body(&app, Method::Get, "/x"), expected);
        }
    }

    #[test]
    fn computes_values() {
        let error = r#"{"error":"Internal Server Error"}"#;
        let (max, min) = (i64::MAX, i64::MIN);
        let x = json!({"input": 0});
        let lit = |value: Value| json!({"lit": value});
        let op = |name: &str, a: Value, b: Value| json!({name: [lit(a), lit(b)]});
        let fails = op("//", json!(1), json!(0));
        let pair = json!({"new": {"type": 0, "values": [x, {"list": [{"lit": 1}]}]}});
        let cases = [
            (op("+", json!(2), json!(3)), "5"),
            (op("-", json!(2), json!(3)), "-1"),
            (op("*", json!(2), json!(3)), "6"),
            (op("//", json!(-7), json!(2)), "-4"),
            (op("%", json!(-7), json!(2)), "1"),
            (op("+", json!(max), json!(1)), error),
            (op("-", json!(min), json!(1)), error),
            (op("*", json!(max), json!(2)), error),
            (op("//", json!(min), json!(-1)), error),
            (op("%", json!(1), json!(0)), error),
            (op("+", json!(1), json!(null)), error),
            (op("<", json!(1), json!("1")), error),
            (op("<", json!(1), json!(2)), "true"),
            (op("<=", json!(2), json!(2)), "true"),
            (op(">", json!(2), json!(2)), "false"),
            (op(">=", json!("\u{ffff}"), json!("\u{10000}")), "false"),
            (op("min", json!(1), json!(2)), "1"),
            (op("max", json!("a"), json!("b")), "\"b\""),
            (op("or", json!(0), json!("b")), "\"b\""),
            (op("and", json!(""), json!("b")), "\"\""),
            (json!({"and": [{"lit": 0}, fails]}), "0"),
            (json!({"or": [x, fails]}), "\"\u{e9}x\""),
            (json!({"and": [x, fails]}), error),
            (json!({"if": [{"list": []}, fails, {"lit": 2}]}), "2"),
            (json!({"if": [pair, {"lit": 1}, fails]}), "1"),
            (json!({"not": x}), "false"),
            (json!({"len": x}), "2"),
            (json!({"len": {"list": [x, x, x]}}), "3"),
            (json!({"len": {"lit": 1}}), error),
            (json!({"field": [pair, 0]}), "\"\u{e9}x\""),
            (json!({"len": {"field": [pair, 1]}}), "1"),
            (json!({"field": [pair, 2]}), error),
            (json!({"field": [x, 0]}), error),
            (
                json!({"if": [x, pair, {"lit": null}]}),
                "{\"a\":\"\u{e9}x\",\"\\\"b\\\"\":[1]}",
            ),
            (json!({"==": [pair, pair]}), "true"),
            (json!({"is_none": pair}), "false"),
            (json!({"is_none": {"list": []}}), "false"),
            (json!({"is_none": {"field": [pair, 1]}}), "false"),
            (json!({"is_none": {"if": [x, {"lit": null}, pair]}}), "true"),
            (
                json!({"if": [{"and": [x, {">": [{"len": x}, {"lit": 1}]}]}, {"lit": 1}, {"lit": 2}]}),
                "1",
            ),
            // The failure comes after part of the body is written.
            (json!({"list": [x, fails]}), error),
        ];
        for (value, expected) in cases {
            let code = json!([{"return": value}]);
            let app = build(json!([text_route("/{a}", &["a"], code)])).unwrap();
            assert_eq!(body(&app, Method::Get, "/\u{e9}x"), expected, "{value}");
        }
    }

    #[test]
    fn keeps_locals() {
        let set = |local: usize, value: Value| json!({"let": {"local": local, "value": value}});
        let x = json!({"input": 0});
        let code = json!([
            set(0, json!({"len": x})),
            when(
                json!({">": [{"local": 0}, {"lit": 1}]}),
                json!([set(1, json!({"list": [x, {"local": 0}]}))]),
                json!([set(1, json!({"lit": null}))]),
            ),
            when(json!({"==": [x, {"lit": "stop"}]}), json!([set(2, json!({"lit": 1}))]), json!([])),
            {"return": {"list": [{"local": 1}, {"local": 0}, {"local": 2}]}},
        ]);
        let mut route = text_route("/{a}", &["a"], code);
        route["locals"] = json!(3);
        let app = build(json!([route])).unwrap();
        assert_eq!(body(&app, Method::Get, "/a"), "[null,1,null]");
        assert_eq!(body(&app, Method::Get, "/ab"), "[[\"ab\",2],2,null]");
        assert_eq!(body(&app, Method::Get, "/stop"), "[[\"stop\",4],4,1]");
    }

    #[test]
    fn unread_local_still_fails() {
        let divide = json!({"//": [{"lit": 1}, {"lit": 0}]});
        let mut route = route(
            "GET",
            "/",
            json!([{"let": {"local": 0, "value": divide}}, lit(1)[0]]),
        );
        route["locals"] = json!(1);
        let app = build(json!([route])).unwrap();
        let error = r#"{"error":"Internal Server Error"}"#;
        assert_eq!(body(&app, Method::Get, "/"), error);
    }

    #[test]
    fn old_handlers_compute_values() {
        let sum = json!({"+": [{"lit": 1}, {"lit": 2}]});
        let code = json!([{"respond": {"status": 200, "headers": [], "body": [{"json": "["}, sum, {"json": "]"}]}}]);
        let app = build(json!([route("GET", "/", code)])).unwrap();
        assert_eq!(body(&app, Method::Get, "/"), "[3]");
    }

    #[test]
    fn old_handlers_receive_query_results() {
        let query = |mode| json!({"sql": "", "mode": mode, "args": []});
        let respond = |body| json!([{"respond": {"status": 200, "headers": [], "body": body}}]);
        let is_none = |index: usize| json!({"is_none": {"query": index}});
        let mut route = route(
            "GET",
            "/",
            json!([
                when(is_none(0), lit("none"), json!([])),
                when(
                    json!({"not": is_none(1)}),
                    respond(json!([{"query": 0}, {"json": ";"}, {"query": 2}])),
                    json!([])
                ),
                respond(json!([{"query": 2}]))[0],
            ]),
        );
        route["queries"] = json!([query("maybe"), query("maybe"), query("many")]);
        let app = build(json!([route])).unwrap();

        let cases = [
            (["null", "{}", "[]"], "\"none\""),
            (["{}", "{}", "[]"], "{};[]"),
            (["{}", "null", "[]"], "[]"),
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
        let query = |args| json!({"sql": "", "mode": "maybe", "args": args});
        let cases = [
            (
                json!([query(json!([{"input": 0}]))]),
                lit(0),
                "unknown input",
            ),
            (
                json!([query(json!([]))]),
                json!([{"return": {"query": 1}}]),
                "unknown query",
            ),
            (
                json!(vec![query(json!([])); 17]),
                lit(0),
                "more than 16 queries",
            ),
        ];
        for (queries, code, expected) in cases {
            let mut route = route("GET", "/", code);
            route["queries"] = queries;
            let error = build(json!([route])).err().unwrap();
            assert!(error.contains(expected), "{error}");
        }
    }

    #[test]
    fn rejects_bad_inputs() {
        let cases = [
            (
                json!({"in": "path", "name": "a", "type": "int"}),
                "unknown path input",
            ),
            (
                json!({"in": "query", "name": "a", "type": {"list": "int"}}),
                "unsupported type",
            ),
            (
                json!({"in": "query", "name": "a", "type": {"type": 0}}),
                "unsupported type",
            ),
            (
                json!({"in": "query", "name": "a", "type": "int", "default": null}),
                "not a int",
            ),
            (
                json!({"in": "query", "name": "a", "type": {"optional": "int"}, "default": "1"}),
                "not a int",
            ),
            (
                json!({"in": "query", "name": "a", "type": "float"}),
                "invalid IR",
            ),
        ];
        for (input, expected) in cases {
            let mut route = route("GET", "/", lit(0));
            route["inputs"] = json!([input]);
            let error = build(json!([route])).err().unwrap();
            assert!(error.contains(expected), "{error}");
        }
    }

    #[test]
    fn rejects_bad_ir() {
        let equal = json!({"==": [{"lit": 1}, {"lit": 1}]});
        let no_content =
            json!({"method": "GET", "path": "/", "status": 204, "inputs": [], "code": lit(0)});
        let many: String = (0..=MAX_PARAMS).map(|i| format!("/{{p{i}}}")).collect();
        let code = |code| route("GET", "/", code);
        let cases = [
            (code(json!([{"return": {"input": 0}}])), "unknown input"),
            (
                code(json!([{"return": {"new": {"type": 2, "values": []}}}])),
                "unknown type",
            ),
            (
                code(json!([{"return": {"new": {"type": 1, "values": [{"lit": 1}]}}}])),
                "wrong number of values for Empty",
            ),
            (
                code(json!([{"return": {"==": [{"json": "1"}, {"lit": 1}]}}])),
                "unsupported value",
            ),
            (code(json!([{"return": {"local": 0}}])), "unknown local"),
            (
                code(json!([{"let": {"local": 0, "value": {"lit": 1}}}, lit(1)[0]])),
                "unknown local",
            ),
            (code(json!([{"return": {"lit": 1.5}}])), "invalid IR"),
            (code(json!([{"return": {"lit": 1u64 << 63}}])), "invalid IR"),
            (
                code(json!([{"abort": {"status": 200, "message": ""}}])),
                "abort with status 200",
            ),
            (no_content, "cannot have a body"),
            (code(json!([])), "every path must end"),
            (
                code(json!([when(equal.clone(), lit(1), json!([]))])),
                "every path must end",
            ),
            (code(json!([lit(1)[0], lit(1)[0]])), "never runs"),
            (
                code(json!([when(equal, lit(1), lit(2)), lit(3)[0]])),
                "never runs",
            ),
            (code(json!([{"nope": 1}])), "invalid IR"),
            (route("BREW", "/", lit(0)), "unsupported method"),
            (route("GET", "x", lit(0)), "must start with"),
            (route("GET", "/{a}.json", lit(0)), "whole segment"),
            (route("GET", "/{a}/{a}", lit(0)), "duplicate param"),
            (route("GET", &many, lit(0)), "more than 16 params"),
        ];
        for (route, expected) in cases {
            let error = build(json!([route])).err().unwrap();
            assert!(error.contains(expected), "{error}");
        }
        let bad_field = r#"{"version": 5, "types": [{"name": "A", "fields": [["b", {"list": {"type": 1}}]]}], "routes": []}"#;
        let error = App::from_ir(bad_field).err().unwrap();
        assert_eq!(error, "A: unknown type 1");
        assert!(App::from_ir("{").is_err());

        // `code` is the 4th level, and each list adds two.
        let nested =
            |depth| (0..depth).fold(json!({"lit": 1}), |value, _| json!({"list": [value]}));
        assert!(build(json!([code(json!([{"return": nested(60)}]))])).is_ok());
        assert!(build(json!([code(json!([{"return": nested(61)}]))])).is_err());
        assert!(App::from_ir(r#"{"version": 4, "types": [], "routes": []}"#).is_err());
    }
}
