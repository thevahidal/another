use bumpalo::Bump;
use cranelift::codegen::ir::{BlockCall, FuncRef, Inst, JumpTableData, MemFlagsData};
use cranelift::prelude::*;
use cranelift_jit::{JITBuilder, JITModule};
use cranelift_module::{FuncId, Linkage, Module, default_libcall_names};

use crate::data::{Data, Literal, floor_divide, floor_remainder};
use crate::inputs::Scalars;
use crate::ir::{Dataclass, Expression, Fetch, Headers, Route, Statement};
use crate::json;
use crate::response::Response;

/// Cranelift only compiles for 64-bit machines.
const POINTER: Type = types::I64;

pub const MAX_QUERIES: usize = 16;

/// The JSON of each query's result.
pub type Results = [Vec<u8>; MAX_QUERIES];

/// The values of a list or dataclass while it is made.
type Items<'a> = bumpalo::collections::Vec<'a, Data<'a>>;

/// A compiled handler. It writes the body, unless that is constant, and returns the
/// index of its response, or `FETCH` plus a group of queries to run before `resume`
/// continues after them. Its locals are kept in memory meanwhile.
pub type Handler = extern "C" fn(
    &Scalars<'_>,
    &Results,
    &mut Vec<u8>,
    &Bump,
    &Fetched<'_>,
    *mut &Data<'_>,
    &mut Arguments<'_>,
    usize,
) -> u32;

pub const FETCH: u32 = 1 << 31;

/// The arguments of the group of queries that the handler waits for.
pub type Arguments<'a> = Vec<Data<'a>>;

/// The value of each typed query, or `None` when it failed.
pub type Fetched<'a> = [Option<Data<'a>>; MAX_QUERIES];

/// `None` ends the handler with a logged 500.
type Operation = for<'a> fn(Data<'a>, Data<'a>) -> Option<Data<'a>>;

// Machine code only passes these references along as addresses and never looks inside.
extern "C" fn equal(left: &Data, right: &Data) -> bool {
    left == right
}

extern "C" fn write_literal(body: &mut Vec<u8>, text: &&str) {
    body.extend_from_slice(text.as_bytes());
}

extern "C" fn write_scalar(body: &mut Vec<u8>, scalar: &Data) {
    scalar.write_json(body);
}

extern "C" fn is_true(data: &Data) -> bool {
    data.is_true()
}

extern "C" fn operate<'a>(
    arena: &'a Bump,
    operation: &Operation,
    left: &Data<'a>,
    right: &Data<'a>,
) -> Option<&'a Data<'a>> {
    operation(*left, *right).map(|result| &*arena.alloc(result))
}

extern "C" fn start_items<'a>(arena: &'a Bump) -> &'a mut Items<'a> {
    arena.alloc(Items::new_in(arena))
}

extern "C" fn add_item<'a>(items: &mut Items<'a>, item: &Data<'a>) {
    items.push(*item);
}

extern "C" fn make_list<'a>(arena: &'a Bump, items: &'a Items<'a>) -> &'a Data<'a> {
    arena.alloc(Data::List(items))
}

extern "C" fn make_object<'a>(
    arena: &'a Bump,
    items: &'a Items<'a>,
    dataclass: &'a Dataclass,
) -> &'a Data<'a> {
    arena.alloc(Data::Object(dataclass, items))
}

extern "C" fn add_argument<'a>(arguments: &mut Arguments<'a>, value: &Data<'a>) {
    arguments.push(*value);
}

extern "C" fn fetched<'a>(fetched: &'a Fetched<'a>, index: usize) -> Option<&'a Data<'a>> {
    fetched[index].as_ref()
}

extern "C" fn scalar_is_none(scalar: &Data) -> bool {
    *scalar == Data::Null
}

extern "C" fn result_is_none(result: &Vec<u8>) -> bool {
    result == b"null"
}

extern "C" fn write_result(body: &mut Vec<u8>, result: &Vec<u8>) {
    body.extend_from_slice(result);
}

/// The functions above, as machine code refers to them.
#[derive(Clone, Copy, Debug)]
enum Helper {
    Equal,
    WriteLiteral,
    WriteScalar,
    ScalarIsNone,
    WriteResult,
    ResultIsNone,
    IsTrue,
    Operate,
    StartItems,
    AddItem,
    MakeList,
    MakeObject,
    Fetched,
    AddArgument,
}

impl Helper {
    const ALL: [Helper; 14] = [
        Helper::Equal,
        Helper::WriteLiteral,
        Helper::WriteScalar,
        Helper::ScalarIsNone,
        Helper::WriteResult,
        Helper::ResultIsNone,
        Helper::IsTrue,
        Helper::Operate,
        Helper::StartItems,
        Helper::AddItem,
        Helper::MakeList,
        Helper::MakeObject,
        Helper::Fetched,
        Helper::AddArgument,
    ];

    /// The address, the number of arguments and the type returned.
    fn describe(self) -> (*const u8, usize, Option<Type>) {
        match self {
            Helper::Equal => (equal as *const u8, 2, Some(types::I8)),
            Helper::WriteLiteral => (write_literal as *const u8, 2, None),
            Helper::WriteScalar => (write_scalar as *const u8, 2, None),
            Helper::ScalarIsNone => (scalar_is_none as *const u8, 1, Some(types::I8)),
            Helper::WriteResult => (write_result as *const u8, 2, None),
            Helper::ResultIsNone => (result_is_none as *const u8, 1, Some(types::I8)),
            Helper::IsTrue => (is_true as *const u8, 1, Some(types::I8)),
            Helper::Operate => (operate as *const u8, 4, Some(POINTER)),
            Helper::StartItems => (start_items as *const u8, 1, Some(POINTER)),
            Helper::AddItem => (add_item as *const u8, 2, None),
            Helper::MakeList => (make_list as *const u8, 2, Some(POINTER)),
            Helper::MakeObject => (make_object as *const u8, 3, Some(POINTER)),
            Helper::Fetched => (fetched as *const u8, 2, Some(POINTER)),
            Helper::AddArgument => (add_argument as *const u8, 2, None),
        }
    }
}

/// Compiles handlers to machine code, collecting the responses they can return.
pub struct Compiler {
    module: JITModule,
    /// By `Helper`.
    helpers: Vec<FuncId>,
    handlers: Vec<FuncId>,
    responses: Vec<Response>,
}

impl Compiler {
    pub fn new() -> Result<Self, String> {
        let flags = [("opt_level", "speed")];
        let mut builder =
            JITBuilder::with_flags(&flags, default_libcall_names()).map_err(to_string)?;
        for helper in Helper::ALL {
            builder.symbol(format!("{helper:?}"), helper.describe().0);
        }

        let mut module = JITModule::new(builder);
        let helpers = Helper::ALL
            .into_iter()
            .map(|helper| {
                let (_, pointers, returns) = helper.describe();
                let signature = signature(&module, pointers, returns);
                module
                    .declare_function(&format!("{helper:?}"), Linkage::Import, &signature)
                    .map_err(to_string)
            })
            .collect::<Result<_, _>>()?;
        Ok(Compiler {
            module,
            helpers,
            handlers: Vec::new(),
            responses: Vec::new(),
        })
    }

    /// Returns the groups of typed queries in the route.
    pub fn add(&mut self, route: &Route, types: &[Dataclass]) -> Result<Vec<Vec<Fetch>>, String> {
        if route.queries.len() > MAX_QUERIES {
            return Err(format!("more than {MAX_QUERIES} queries"));
        }
        let mut context = self.module.make_context();
        context.func.signature = signature(&self.module, 8, Some(types::I32));
        let mut builder_context = FunctionBuilderContext::new();
        let mut builder = FunctionBuilder::new(&mut context.func, &mut builder_context);

        let entry = builder.create_block();
        builder.append_block_params_for_function_params(entry);
        // Filled last, when every place to resume is known.
        let dispatch = builder.create_block();
        builder.switch_to_block(entry);
        builder.ins().jump(dispatch, &[]);
        let start = builder.create_block();
        builder.switch_to_block(start);

        let helpers = self
            .helpers
            .iter()
            .map(|&id| self.module.declare_func_in_func(id, builder.func))
            .collect();
        let mut function = FunctionCompiler {
            scalars: builder.block_params(entry)[0],
            results: builder.block_params(entry)[1],
            body: builder.block_params(entry)[2],
            arena: builder.block_params(entry)[3],
            fetched: builder.block_params(entry)[4],
            locals: builder.block_params(entry)[5],
            arguments: builder.block_params(entry)[6],
            groups: Vec::new(),
            resumes: vec![start],
            helpers,
            builder,
            route,
            types,
            responses: &mut self.responses,
        };
        if !function.block(&route.code)? {
            return Err("every path must end in a return or abort".to_string());
        }
        function.jump_to_resume(entry, dispatch);
        let groups = function.groups;
        function.builder.seal_all_blocks();
        function.builder.finalize(self.module.target_config());

        let id = self
            .module
            .declare_anonymous_function(&context.func.signature)
            .map_err(to_string)?;
        self.module
            .define_function(id, &mut context)
            .map_err(to_string)?;
        self.handlers.push(id);
        Ok(groups)
    }

    /// Returns the handlers in the order they were added.
    pub fn finish(mut self) -> Result<(Vec<Handler>, Vec<Response>), String> {
        self.module.finalize_definitions().map_err(to_string)?;
        let handlers = self
            .handlers
            .iter()
            .map(|&id| {
                let code = self.module.get_finalized_function(id);
                // SAFETY: `add` gave the code this signature, and Cranelift never frees it.
                unsafe { std::mem::transmute::<*const u8, Handler>(code) }
            })
            .collect();
        Ok((handlers, self.responses))
    }
}

/// Every function here, ours and compiled, takes only pointers.
fn signature(module: &JITModule, pointers: usize, returns: Option<Type>) -> Signature {
    let pointer = AbiParam::new(POINTER);
    let mut signature = module.make_signature();
    signature.params = vec![pointer; pointers];
    signature.returns.extend(returns.map(AbiParam::new));
    signature
}

fn to_string(error: impl std::fmt::Display) -> String {
    error.to_string()
}

struct FunctionCompiler<'a> {
    builder: FunctionBuilder<'a>,
    scalars: Value,
    results: Value,
    body: Value,
    arena: Value,
    fetched: Value,
    locals: Value,
    arguments: Value,
    /// Each group's queries are numbered in order, after the 0.4 ones.
    groups: Vec<Vec<Fetch>>,
    /// Where to continue: at the start, then after each group.
    resumes: Vec<Block>,
    /// By `Helper`.
    helpers: Vec<FuncRef>,
    route: &'a Route,
    types: &'a [Dataclass],
    responses: &'a mut Vec<Response>,
}

/// A piece of a response body.
enum Part<'a> {
    Json(String),
    Value(&'a Expression),
}

impl<'a> FunctionCompiler<'a> {
    fn jump_to_resume(&mut self, entry: Block, dispatch: Block) {
        self.builder.switch_to_block(dispatch);
        let resume = self.builder.block_params(entry)[7];
        let pool = &mut self.builder.func.dfg.value_lists;
        let calls: Vec<_> = self
            .resumes
            .iter()
            .map(|&block| BlockCall::new(block, [], pool))
            .collect();
        let table = JumpTableData::new(calls[0], &calls);
        let table = self.builder.create_jump_table(table);
        let resume = self.builder.ins().ireduce(types::I32, resume);
        self.builder.ins().br_table(resume, table);
    }

    /// Returns whether every path through the block ends the handler.
    fn block(&mut self, code: &'a [Statement]) -> Result<bool, String> {
        let mut has_ended = false;
        for statement in code {
            if has_ended {
                return Err("there is code that never runs".to_string());
            }
            has_ended = match statement {
                Statement::Fetch(group) => {
                    self.fetch(group)?;
                    false
                }
                Statement::Let { local, value } => {
                    let value = self.data(value)?;
                    self.set_local(*local, value)?;
                    false
                }
                Statement::If {
                    condition,
                    then,
                    otherwise,
                } => self.branch(condition, then, otherwise)?,
                Statement::Return(value) => {
                    self.return_value(value.as_ref())?;
                    true
                }
                Statement::Abort { status, message } => {
                    if !(400..600).contains(status) {
                        return Err(format!("abort with status {status}"));
                    }
                    self.respond(Response::error_message(*status, message));
                    true
                }
                Statement::Respond {
                    status,
                    headers,
                    body,
                } => {
                    let mut parts = Vec::new();
                    for value in body {
                        self.flatten(value, &mut parts)?;
                    }
                    self.write(*status, headers, parts)?;
                    true
                }
            };
        }
        Ok(has_ended)
    }

    fn branch(
        &mut self,
        condition: &Expression,
        then: &'a [Statement],
        otherwise: &'a [Statement],
    ) -> Result<bool, String> {
        let holds = self.condition(condition)?;
        let then_block = self.builder.create_block();
        let else_block = self.builder.create_block();
        let next_block = self.builder.create_block();
        self.builder
            .ins()
            .brif(holds, then_block, &[], else_block, &[]);

        let mut have_ended = true;
        for (block, code) in [(then_block, then), (else_block, otherwise)] {
            self.builder.switch_to_block(block);
            if !self.block(code)? {
                self.builder.ins().jump(next_block, &[]);
                have_ended = false;
            }
        }
        if !have_ended {
            self.builder.switch_to_block(next_block);
        }
        Ok(have_ended)
    }

    fn condition(&mut self, condition: &Expression) -> Result<Value, String> {
        match condition {
            Expression::Equal(sides) => {
                let sides = [self.data(&sides[0])?, self.data(&sides[1])?];
                Ok(self.call(Helper::Equal, &sides))
            }
            Expression::NotEqual(sides) => {
                let sides = [self.data(&sides[0])?, self.data(&sides[1])?];
                let equal = self.call(Helper::Equal, &sides);
                Ok(self.not(equal))
            }
            Expression::Not(condition) => {
                let holds = self.condition(condition)?;
                Ok(self.not(holds))
            }
            Expression::IsNone(value) => match **value {
                Expression::Query(index) => {
                    let result = self.result(index)?;
                    Ok(self.call(Helper::ResultIsNone, &[result]))
                }
                _ => {
                    let scalar = self.data(value)?;
                    Ok(self.call(Helper::ScalarIsNone, &[scalar]))
                }
            },
            _ => {
                let value = self.data(condition)?;
                Ok(self.call(Helper::IsTrue, &[value]))
            }
        }
    }

    fn not(&mut self, holds: Value) -> Value {
        self.builder.ins().icmp_imm_u(IntCC::Equal, holds, 0)
    }

    fn return_value(&mut self, value: Option<&'a Expression>) -> Result<(), String> {
        let (status, headers) = (self.route.status, &self.route.headers);
        let Some(value) = value else {
            self.respond(Response::new(status, headers, Some(""))?);
            return Ok(());
        };
        if matches!(status, 204 | 205 | 304) {
            return Err(format!("status {status} cannot have a body"));
        }

        let mut headers = headers.clone();
        let is_content_type = |name: &str| name.eq_ignore_ascii_case("content-type");
        if !headers.iter().any(|(name, _)| is_content_type(name)) {
            headers.push(("content-type".to_string(), "application/json".to_string()));
        }
        let mut parts = Vec::new();
        self.flatten(value, &mut parts)?;
        self.write(status, &headers, parts)
    }

    /// Splits a value into the JSON that is known now and the values that are not.
    fn flatten(&self, value: &'a Expression, parts: &mut Vec<Part<'a>>) -> Result<(), String> {
        match value {
            Expression::Json(text) => add_json(parts, text),
            Expression::Lit(literal) => {
                let mut text = Vec::new();
                literal.scalar().write_json(&mut text);
                add_json(parts, &String::from_utf8_lossy(&text));
            }
            Expression::New { dataclass, values } => {
                let dataclass = self.dataclass(*dataclass, values)?;
                for (index, ((name, _), value)) in dataclass.fields.iter().zip(values).enumerate() {
                    let mut key = if index == 0 { b"{" } else { b"," }.to_vec();
                    json::write_string(&mut key, name);
                    key.push(b':');
                    add_json(parts, &String::from_utf8_lossy(&key));
                    self.flatten(value, parts)?;
                }
                add_json(parts, if values.is_empty() { "{}" } else { "}" });
            }
            Expression::List(values) => {
                add_json(parts, "[");
                for (index, value) in values.iter().enumerate() {
                    if index > 0 {
                        add_json(parts, ",");
                    }
                    self.flatten(value, parts)?;
                }
                add_json(parts, "]");
            }
            _ => parts.push(Part::Value(value)),
        }
        Ok(())
    }

    fn write(&mut self, status: u16, headers: &Headers, parts: Vec<Part>) -> Result<(), String> {
        if let [] | [Part::Json(_)] = &parts[..] {
            let body = match parts.into_iter().next() {
                Some(Part::Json(text)) => text,
                _ => String::new(),
            };
            self.respond(Response::new(status, headers, Some(&body))?);
            return Ok(());
        }
        for part in parts {
            let (write, value) = match part {
                Part::Json(text) => {
                    let text: &'static str = text.leak();
                    (Helper::WriteLiteral, self.constant(text))
                }
                Part::Value(Expression::Query(index)) => {
                    (Helper::WriteResult, self.result(*index)?)
                }
                Part::Value(value) => (Helper::WriteScalar, self.data(value)?),
            };
            self.run(write, &[self.body, value]);
        }
        self.respond(Response::new(status, headers, None)?);
        Ok(())
    }

    /// Ends the handler.
    fn respond(&mut self, response: Response) {
        let index = self.responses.len() as i64;
        self.responses.push(response);
        let index = self.builder.ins().iconst(types::I32, index);
        self.builder.ins().return_(&[index]);
    }

    fn run(&mut self, helper: Helper, args: &[Value]) -> Inst {
        let function = self.helpers[helper as usize];
        self.builder.ins().call(function, args)
    }

    /// For a helper that returns a value.
    fn call(&mut self, helper: Helper, args: &[Value]) -> Value {
        let call = self.run(helper, args);
        self.builder.inst_results(call)[0]
    }

    // These return addresses, as the helpers take them.

    fn data(&mut self, value: &Expression) -> Result<Value, String> {
        match value {
            Expression::Input(index) if *index < self.route.inputs.len() => {
                Ok(self.element::<Data>(self.scalars, *index))
            }
            Expression::Input(index) => Err(format!("unknown input {index}")),
            Expression::Lit(literal) => {
                let literal: &'static Literal = Box::leak(Box::new(literal.clone()));
                Ok(self.constant(literal.scalar()))
            }
            Expression::Equal(_)
            | Expression::NotEqual(_)
            | Expression::Not(_)
            | Expression::IsNone(_) => {
                let holds = self.condition(value)?;
                let [yes, no] = [true, false].map(|value| self.constant(Data::Bool(value)));
                Ok(self.builder.ins().select(holds, yes, no))
            }
            Expression::Local(index) => {
                let address = self.local(*index)?;
                Ok(self
                    .builder
                    .ins()
                    .load(POINTER, MemFlagsData::trusted(), address, 0))
            }
            Expression::New { dataclass, values } => {
                let dataclass = self.dataclass(*dataclass, values)?.clone();
                let items = self.items(values)?;
                let dataclass = self.constant(dataclass);
                Ok(self.call(Helper::MakeObject, &[self.arena, items, dataclass]))
            }
            Expression::List(values) => {
                let items = self.items(values)?;
                Ok(self.call(Helper::MakeList, &[self.arena, items]))
            }
            Expression::And(sides) => {
                let left = self.data(&sides[0])?;
                let holds = self.call(Helper::IsTrue, &[left]);
                self.choose(holds, |this| this.data(&sides[1]), |_| Ok(left))
            }
            Expression::Or(sides) => {
                let left = self.data(&sides[0])?;
                let holds = self.call(Helper::IsTrue, &[left]);
                self.choose(holds, |_| Ok(left), |this| this.data(&sides[1]))
            }
            Expression::If(parts) => {
                let holds = self.condition(&parts[0])?;
                self.choose(
                    holds,
                    |this| this.data(&parts[1]),
                    |this| this.data(&parts[2]),
                )
            }
            Expression::Less(sides) => {
                self.binary("<", sides, |a, b| Some(Data::Bool(a.compare(b)?.is_lt())))
            }
            Expression::LessOrEqual(sides) => {
                self.binary("<=", sides, |a, b| Some(Data::Bool(a.compare(b)?.is_le())))
            }
            Expression::Greater(sides) => {
                self.binary(">", sides, |a, b| Some(Data::Bool(a.compare(b)?.is_gt())))
            }
            Expression::GreaterOrEqual(sides) => {
                self.binary(">=", sides, |a, b| Some(Data::Bool(a.compare(b)?.is_ge())))
            }
            Expression::Min(sides) => self.binary("min", sides, |a, b| {
                Some(if b.compare(a)?.is_lt() { b } else { a })
            }),
            Expression::Max(sides) => self.binary("max", sides, |a, b| {
                Some(if b.compare(a)?.is_gt() { b } else { a })
            }),
            Expression::Add(sides) => {
                self.binary("+", sides, |a, b| a.calculate(b, i64::checked_add))
            }
            Expression::Subtract(sides) => {
                self.binary("-", sides, |a, b| a.calculate(b, i64::checked_sub))
            }
            Expression::Multiply(sides) => {
                self.binary("*", sides, |a, b| a.calculate(b, i64::checked_mul))
            }
            Expression::Divide(sides) => {
                self.binary("//", sides, |a, b| a.calculate(b, floor_divide))
            }
            Expression::Remainder(sides) => {
                self.binary("%", sides, |a, b| a.calculate(b, floor_remainder))
            }
            Expression::Len(value) => {
                let value = self.data(value)?;
                Ok(self.operate("len", value, value, |value, _| value.len()))
            }
            Expression::Field(value, index) => {
                let value = self.data(value)?;
                let index = self.constant(Data::Int(*index as i64));
                Ok(self.operate("field", value, index, |value, index| value.field(index)))
            }
            Expression::Query(_) | Expression::Json(_) => Err("unsupported value".to_string()),
        }
    }

    fn binary(
        &mut self,
        name: &str,
        sides: &[Expression; 2],
        operation: Operation,
    ) -> Result<Value, String> {
        let [left, right] = [self.data(&sides[0])?, self.data(&sides[1])?];
        Ok(self.operate(name, left, right, operation))
    }

    fn operate(&mut self, name: &str, left: Value, right: Value, operation: Operation) -> Value {
        let operation = self.constant(operation);
        let result = self.call(Helper::Operate, &[self.arena, operation, left, right]);
        let reason = match name {
            "+" | "-" | "*" => "a result over 64 bits",
            "//" => "division by zero or a result over 64 bits",
            "%" => "division by zero",
            _ => "unexpected types",
        };
        let mut response = Response::error(500);
        response.problem = Some(format!("{name} failed: {reason}"));
        self.unless_null(result, response);
        result
    }

    /// Ends the handler with `response` when `address` is null.
    fn unless_null(&mut self, address: Value, response: Response) {
        let next_block = self.builder.create_block();
        let failed_block = self.builder.create_block();
        self.builder.set_cold_block(failed_block);
        self.builder
            .ins()
            .brif(address, next_block, &[], failed_block, &[]);
        self.builder.switch_to_block(failed_block);
        self.respond(response);
        self.builder.switch_to_block(next_block);
    }

    /// Gives the arguments, waits for the queries and sets their locals. A failed
    /// query was logged already.
    fn fetch(&mut self, group: &'a [Fetch]) -> Result<(), String> {
        if self.route.method != "GET" {
            return Err("queries are only in GET handlers until step 6".to_string());
        }
        let first = self.route.queries.len() + self.groups.iter().map(Vec::len).sum::<usize>();
        if first + group.len() > MAX_QUERIES {
            return Err(format!("more than {MAX_QUERIES} queries"));
        }
        for fetch in group {
            for argument in &fetch.args {
                let value = self.data(&argument.value)?;
                self.run(Helper::AddArgument, &[self.arguments, value]);
            }
        }
        let code = self
            .builder
            .ins()
            .iconst(types::I32, i64::from(FETCH) + self.groups.len() as i64);
        self.builder.ins().return_(&[code]);
        self.groups.push(group.to_vec());

        let resume = self.builder.create_block();
        self.resumes.push(resume);
        self.builder.switch_to_block(resume);
        for (index, fetch) in (first..).zip(group) {
            let index = self.builder.ins().iconst(POINTER, index as i64);
            let value = self.call(Helper::Fetched, &[self.fetched, index]);
            self.unless_null(value, Response::error(500));
            self.set_local(fetch.local, value)?;
        }
        Ok(())
    }

    fn set_local(&mut self, index: usize, value: Value) -> Result<(), String> {
        let address = self.local(index)?;
        self.builder
            .ins()
            .store(MemFlagsData::trusted(), value, address, 0);
        Ok(())
    }

    /// Runs only one of the sides.
    fn choose(
        &mut self,
        holds: Value,
        then: impl FnOnce(&mut Self) -> Result<Value, String>,
        otherwise: impl FnOnce(&mut Self) -> Result<Value, String>,
    ) -> Result<Value, String> {
        let chosen = self.builder.declare_var(POINTER);
        let [then_block, else_block, next_block] = [(); 3].map(|_| self.builder.create_block());
        self.builder
            .ins()
            .brif(holds, then_block, &[], else_block, &[]);

        self.builder.switch_to_block(then_block);
        let value = then(self)?;
        self.builder.def_var(chosen, value);
        self.builder.ins().jump(next_block, &[]);

        self.builder.switch_to_block(else_block);
        let value = otherwise(self)?;
        self.builder.def_var(chosen, value);
        self.builder.ins().jump(next_block, &[]);

        self.builder.switch_to_block(next_block);
        Ok(self.builder.use_var(chosen))
    }

    fn items(&mut self, values: &[Expression]) -> Result<Value, String> {
        let items = self.call(Helper::StartItems, &[self.arena]);
        for value in values {
            let value = self.data(value)?;
            self.run(Helper::AddItem, &[items, value]);
        }
        Ok(items)
    }

    fn dataclass(&self, index: usize, values: &[Expression]) -> Result<&'a Dataclass, String> {
        let dataclass = self
            .types
            .get(index)
            .ok_or_else(|| format!("unknown type {index}"))?;
        if values.len() != dataclass.fields.len() {
            return Err(format!("wrong number of values for {}", dataclass.name));
        }
        Ok(dataclass)
    }

    /// The address where the local is kept.
    fn local(&mut self, index: usize) -> Result<Value, String> {
        if index >= self.route.locals {
            return Err(format!("unknown local {index}"));
        }
        Ok(self.element::<&Data>(self.locals, index))
    }

    fn result(&mut self, index: usize) -> Result<Value, String> {
        if index >= self.route.queries.len() {
            return Err(format!("unknown query {index}"));
        }
        Ok(self.element::<Vec<u8>>(self.results, index))
    }

    fn element<T>(&mut self, array: Value, index: usize) -> Value {
        let offset = index * size_of::<T>();
        self.builder.ins().iadd_imm_u(array, offset as i64)
    }

    /// Leaked because the compiled code refers to it forever.
    fn constant<T: 'static>(&mut self, value: T) -> Value {
        let address = std::ptr::from_ref(Box::leak(Box::new(value))) as i64;
        self.builder.ins().iconst(POINTER, address)
    }
}

fn add_json(parts: &mut Vec<Part>, text: &str) {
    match parts.last_mut() {
        Some(Part::Json(last)) => last.push_str(text),
        _ => parts.push(Part::Json(text.to_string())),
    }
}
