use cranelift::codegen::ir::FuncRef;
use cranelift::prelude::*;
use cranelift_jit::{JITBuilder, JITModule};
use cranelift_module::{FuncId, Linkage, Module, default_libcall_names};

use crate::ir::{Operator, Statement, Text};
use crate::json;
use crate::response::Response;

pub const MAX_PARAMS: usize = 16;

pub type Params<'a> = [&'a str; MAX_PARAMS];

/// A compiled handler. It writes the body, unless that is constant, and returns
/// the index of its response.
pub type Handler = extern "C" fn(&Params<'_>, &mut Vec<u8>) -> u32;

// Machine code only passes `&&str` along as an address and never looks inside.
extern "C" fn equal(left: &&str, right: &&str) -> bool {
    left == right
}

extern "C" fn write_literal(body: &mut Vec<u8>, text: &&str) {
    body.extend_from_slice(text.as_bytes());
}

extern "C" fn write_param(body: &mut Vec<u8>, text: &&str) {
    json::write_string(body, text);
}

/// Compiles handlers to machine code, collecting the responses they can return.
pub struct Compiler {
    module: JITModule,
    equal: FuncId,
    write_literal: FuncId,
    write_param: FuncId,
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

        let mut module = JITModule::new(builder);
        let mut import = |name, returns: Option<Type>| {
            let signature = signature(&module, returns);
            module
                .declare_function(name, Linkage::Import, &signature)
                .map_err(to_string)
        };
        Ok(Compiler {
            equal: import("equal", Some(types::I8))?,
            write_literal: import("write_literal", None)?,
            write_param: import("write_param", None)?,
            module,
            handlers: Vec::new(),
            responses: Vec::new(),
        })
    }

    pub fn add(&mut self, code: &[Statement], param_names: &[&str]) -> Result<(), String> {
        let mut context = self.module.make_context();
        context.func.signature = signature(&self.module, Some(types::I32));
        let mut builder_context = FunctionBuilderContext::new();
        let mut builder = FunctionBuilder::new(&mut context.func, &mut builder_context);

        let entry = builder.create_block();
        builder.append_block_params_for_function_params(entry);
        builder.switch_to_block(entry);

        let mut function = FunctionCompiler {
            params: builder.block_params(entry)[0],
            body: builder.block_params(entry)[1],
            pointer: self.module.target_config().pointer_type(),
            equal: self.module.declare_func_in_func(self.equal, builder.func),
            write_literal: self
                .module
                .declare_func_in_func(self.write_literal, builder.func),
            write_param: self
                .module
                .declare_func_in_func(self.write_param, builder.func),
            builder,
            param_names,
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

/// Every function here, ours and compiled, takes two pointers.
fn signature(module: &JITModule, returns: Option<Type>) -> Signature {
    let pointer = AbiParam::new(module.target_config().pointer_type());
    let mut signature = module.make_signature();
    signature.params.extend([pointer, pointer]);
    signature.returns.extend(returns.map(AbiParam::new));
    signature
}

fn to_string(error: impl std::fmt::Display) -> String {
    error.to_string()
}

struct FunctionCompiler<'a> {
    builder: FunctionBuilder<'a>,
    params: Value,
    body: Value,
    pointer: Type,
    equal: FuncRef,
    write_literal: FuncRef,
    write_param: FuncRef,
    param_names: &'a [&'a str],
    responses: &'a mut Vec<Response>,
}

impl FunctionCompiler<'_> {
    /// Returns whether the block always returns.
    fn block(&mut self, code: &[Statement]) -> Result<bool, String> {
        for (index, statement) in code.iter().enumerate() {
            match statement {
                Statement::If {
                    left,
                    op,
                    right,
                    then,
                } => self.branch(left, op, right, then)?,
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

    fn branch(
        &mut self,
        left: &Text,
        op: &Operator,
        right: &Text,
        then: &[Statement],
    ) -> Result<(), String> {
        let left = self.address(left)?;
        let right = self.address(right)?;
        let call = self.builder.ins().call(self.equal, &[left, right]);
        let equal = self.builder.inst_results(call)[0];

        let then_block = self.builder.create_block();
        let next_block = self.builder.create_block();
        let (if_equal, if_not_equal) = match op {
            Operator::Equal => (then_block, next_block),
            Operator::NotEqual => (next_block, then_block),
        };
        self.builder
            .ins()
            .brif(equal, if_equal, &[], if_not_equal, &[]);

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
        body: &[Text],
    ) -> Result<(), String> {
        let constant: Option<String> = body
            .iter()
            .map(|part| match part {
                Text::Lit(text) => Some(text.as_str()),
                Text::Param(_) => None,
            })
            .collect();
        let response = Response::new(status, headers, constant.as_deref())?;

        for part in body {
            let text = self.address(part)?;
            if response.body.is_none() {
                let write = match part {
                    Text::Lit(_) => self.write_literal,
                    Text::Param(_) => self.write_param,
                };
                self.builder.ins().call(write, &[self.body, text]);
            }
        }

        let index = self.responses.len() as i64;
        self.responses.push(response);
        let index = self.builder.ins().iconst(types::I32, index);
        self.builder.ins().return_(&[index]);
        Ok(())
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
