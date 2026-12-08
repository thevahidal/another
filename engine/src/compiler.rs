use cranelift::codegen::ir::FuncRef;
use cranelift::prelude::*;
use cranelift_jit::{JITBuilder, JITModule};
use cranelift_module::{FuncId, Linkage, Module, default_libcall_names};

use crate::ir::{Condition, Mode, Operator, Part, Query, Statement, Text};
use crate::json;
use crate::response::Response;

pub const MAX_PARAMS: usize = 16;
pub const MAX_QUERIES: usize = 16;

pub type Params<'a> = [&'a str; MAX_PARAMS];

/// The JSON of each query's result.
pub type Results = [Vec<u8>; MAX_QUERIES];

/// A compiled handler. It writes the body, unless that is constant, and returns
/// the index of its response.
pub type Handler = extern "C" fn(&Params<'_>, &Results, &mut Vec<u8>) -> u32;

// Machine code only passes these references along as addresses and never looks inside.
extern "C" fn equal(left: &&str, right: &&str) -> bool {
    left == right
}

extern "C" fn write_literal(body: &mut Vec<u8>, text: &&str) {
    body.extend_from_slice(text.as_bytes());
}

extern "C" fn write_param(body: &mut Vec<u8>, text: &&str) {
    json::write_string(body, text);
}

extern "C" fn is_none(result: &Vec<u8>) -> bool {
    result == b"null"
}

extern "C" fn write_result(body: &mut Vec<u8>, result: &Vec<u8>) {
    body.extend_from_slice(result);
}

/// For a result that is the whole body, where Python's `data or {}` applies.
extern "C" fn write_result_or_empty(body: &mut Vec<u8>, result: &Vec<u8>) {
    let is_empty = matches!(&result[..], b"null" | b"[]");
    body.extend_from_slice(if is_empty { b"{}" } else { result });
}

/// Compiles handlers to machine code, collecting the responses they can return.
pub struct Compiler {
    module: JITModule,
    equal: FuncId,
    write_literal: FuncId,
    write_param: FuncId,
    is_none: FuncId,
    write_result: FuncId,
    write_result_or_empty: FuncId,
    handlers: Vec<FuncId>,
    responses: Vec<Response>,
}

impl Compiler {
    pub fn new() -> Result<Self, String> {
        let flags = [("opt_level", "speed")];
        let mut builder =
            JITBuilder::with_flags(&flags, default_libcall_names()).map_err(to_string)?;
        builder.symbol("equal", equal as *const u8);
        builder.symbol("write_literal", write_literal as *const u8);
        builder.symbol("write_param", write_param as *const u8);
        builder.symbol("is_none", is_none as *const u8);
        builder.symbol("write_result", write_result as *const u8);
        builder.symbol("write_result_or_empty", write_result_or_empty as *const u8);

        let mut module = JITModule::new(builder);
        let mut import = |name, pointers, returns: Option<Type>| {
            let signature = signature(&module, pointers, returns);
            module
                .declare_function(name, Linkage::Import, &signature)
                .map_err(to_string)
        };
        Ok(Compiler {
            equal: import("equal", 2, Some(types::I8))?,
            write_literal: import("write_literal", 2, None)?,
            write_param: import("write_param", 2, None)?,
            is_none: import("is_none", 1, Some(types::I8))?,
            write_result: import("write_result", 2, None)?,
            write_result_or_empty: import("write_result_or_empty", 2, None)?,
            module,
            handlers: Vec::new(),
            responses: Vec::new(),
        })
    }

    pub fn add(
        &mut self,
        code: &[Statement],
        param_names: &[&str],
        queries: &[Query],
    ) -> Result<(), String> {
        if queries.len() > MAX_QUERIES {
            return Err(format!("more than {MAX_QUERIES} queries"));
        }
        let mut context = self.module.make_context();
        context.func.signature = signature(&self.module, 3, Some(types::I32));
        let mut builder_context = FunctionBuilderContext::new();
        let mut builder = FunctionBuilder::new(&mut context.func, &mut builder_context);

        let entry = builder.create_block();
        builder.append_block_params_for_function_params(entry);
        builder.switch_to_block(entry);

        let mut function = FunctionCompiler {
            params: builder.block_params(entry)[0],
            results: builder.block_params(entry)[1],
            body: builder.block_params(entry)[2],
            pointer: self.module.target_config().pointer_type(),
            equal: self.module.declare_func_in_func(self.equal, builder.func),
            write_literal: self
                .module
                .declare_func_in_func(self.write_literal, builder.func),
            write_param: self
                .module
                .declare_func_in_func(self.write_param, builder.func),
            is_none: self.module.declare_func_in_func(self.is_none, builder.func),
            write_result: self
                .module
                .declare_func_in_func(self.write_result, builder.func),
            write_result_or_empty: self
                .module
                .declare_func_in_func(self.write_result_or_empty, builder.func),
            builder,
            param_names,
            queries,
            responses: &mut self.responses,
        };
        if !function.block(code)? {
            return Err("the code must end in a return".to_string());
        }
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
        Ok(())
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
    let pointer = AbiParam::new(module.target_config().pointer_type());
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
    params: Value,
    results: Value,
    body: Value,
    pointer: Type,
    equal: FuncRef,
    write_literal: FuncRef,
    write_param: FuncRef,
    is_none: FuncRef,
    write_result: FuncRef,
    write_result_or_empty: FuncRef,
    param_names: &'a [&'a str],
    queries: &'a [Query],
    responses: &'a mut Vec<Response>,
}

impl FunctionCompiler<'_> {
    /// Returns whether the block always returns.
    fn block(&mut self, code: &[Statement]) -> Result<bool, String> {
        for (index, statement) in code.iter().enumerate() {
            match statement {
                Statement::If { condition, then } => self.branch(condition, then)?,
                Statement::Return {
                    status,
                    headers,
                    body,
                } => {
                    if index + 1 < code.len() {
                        return Err("there is code after a return".to_string());
                    }
                    self.respond(*status, headers, body)?;
                    return Ok(true);
                }
            }
        }
        Ok(false)
    }

    fn branch(&mut self, condition: &Condition, then: &[Statement]) -> Result<(), String> {
        let (call, negate) = match condition {
            Condition::Compare { left, op, right } => {
                let args = [self.address(left)?, self.address(right)?];
                let call = self.builder.ins().call(self.equal, &args);
                (call, *op == Operator::NotEqual)
            }
            Condition::IsNone { is_none, negate } => {
                let result = self.result_address(*is_none)?;
                if self.queries[*is_none].mode != Mode::One {
                    return Err(format!("query {is_none} is a list and never None"));
                }
                (self.builder.ins().call(self.is_none, &[result]), *negate)
            }
        };
        let holds = self.builder.inst_results(call)[0];

        let then_block = self.builder.create_block();
        let next_block = self.builder.create_block();
        let (if_true, if_false) = if negate {
            (next_block, then_block)
        } else {
            (then_block, next_block)
        };
        self.builder.ins().brif(holds, if_true, &[], if_false, &[]);

        self.builder.switch_to_block(then_block);
        if !self.block(then)? {
            self.builder.ins().jump(next_block, &[]);
        }
        self.builder.switch_to_block(next_block);
        Ok(())
    }

    fn respond(
        &mut self,
        status: u16,
        headers: &[(String, String)],
        body: &[Part],
    ) -> Result<(), String> {
        let constant: Option<String> = body
            .iter()
            .map(|part| match part {
                Part::Text(Text::Lit(text)) => Some(text.as_str()),
                _ => None,
            })
            .collect();
        let response = Response::new(status, headers, constant.as_deref())?;

        for part in body {
            let (write, value) = match part {
                Part::Text(text @ Text::Lit(_)) => (self.write_literal, self.address(text)?),
                Part::Text(text @ Text::Param(_)) => (self.write_param, self.address(text)?),
                Part::Query { query } if body.len() == 1 => {
                    (self.write_result_or_empty, self.result_address(*query)?)
                }
                Part::Query { query } => (self.write_result, self.result_address(*query)?),
            };
            if response.body.is_none() {
                self.builder.ins().call(write, &[self.body, value]);
            }
        }

        let index = self.responses.len() as i64;
        self.responses.push(response);
        let index = self.builder.ins().iconst(types::I32, index);
        self.builder.ins().return_(&[index]);
        Ok(())
    }

    fn result_address(&mut self, query: usize) -> Result<Value, String> {
        if query >= self.queries.len() {
            return Err(format!("unknown query {query}"));
        }
        let offset = query * size_of::<Vec<u8>>();
        Ok(self.builder.ins().iadd_imm_u(self.results, offset as i64))
    }

    /// The address of a `&str`, as the functions above take it.
    fn address(&mut self, text: &Text) -> Result<Value, String> {
        match text {
            Text::Param(name) => {
                let index = self
                    .param_names
                    .iter()
                    .position(|known| known == name)
                    .ok_or_else(|| format!("unknown param {name:?}"))?;
                let offset = index * size_of::<&str>();
                Ok(self.builder.ins().iadd_imm_u(self.params, offset as i64))
            }
            Text::Lit(text) => {
                // Leaked because the compiled code refers to it forever.
                let text: &'static str = text.clone().leak();
                let address: &'static &'static str = Box::leak(Box::new(text));
                let address = std::ptr::from_ref(address) as i64;
                Ok(self.builder.ins().iconst(self.pointer, address))
            }
        }
    }
}
