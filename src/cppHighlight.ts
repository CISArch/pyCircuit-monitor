// 极简 C++ 词法着色：只服务「代码对比」页的 diff 行渲染。
// 不引入高亮库——生成的 C++ 行内语法简单（// 注释、字符串、数字、关键字/内建类型），
// 一个顺序扫描器就够，且每行独立着色不会受 hunk 跳行影响。

export type CppTokenKind = "plain" | "kw" | "type" | "lit" | "str" | "num" | "com" | "pre";

export interface CppToken {
  text: string;
  kind: CppTokenKind;
}

const KEYWORDS = new Set([
  "alignas", "alignof", "asm", "auto", "break", "case", "catch", "class", "const",
  "consteval", "constexpr", "constinit", "const_cast", "continue", "co_await", "co_return",
  "co_yield", "decltype", "default", "delete", "do", "dynamic_cast", "else", "enum",
  "explicit", "export", "extern", "final", "for", "friend", "goto", "if", "inline",
  "mutable", "namespace", "new", "noexcept", "operator", "override", "private",
  "protected", "public", "register", "reinterpret_cast", "requires", "return", "sizeof",
  "static", "static_assert", "static_cast", "struct", "switch", "template", "this",
  "thread_local", "throw", "try", "typedef", "typeid", "typename", "union", "using",
  "virtual", "volatile", "while",
]);

const TYPES = new Set([
  "bool", "char", "char8_t", "char16_t", "char32_t", "double", "float", "int", "long",
  "short", "signed", "unsigned", "void", "wchar_t", "size_t", "ssize_t", "ptrdiff_t",
  "int8_t", "int16_t", "int32_t", "int64_t", "uint8_t", "uint16_t", "uint32_t",
  "uint64_t", "intptr_t", "uintptr_t", "std",
]);

const LITERALS = new Set(["true", "false", "nullptr", "NULL"]);

const ID_START = /[A-Za-z_$]/;
const ID_PART = /[A-Za-z0-9_$]/;
const DIGIT = /[0-9]/;

/** 把一行 C++ 切成着色片段；不保留空白之外的状态。 */
export function tokenizeCpp(line: string): CppToken[] {
  const out: CppToken[] = [];
  const push = (text: string, kind: CppTokenKind) => {
    if (text) out.push({ text, kind });
  };
  let i = 0;

  // 预处理指令（行首空白后 #）单独着色；#include 的 <...> 当作字符串。
  const pre = /^(\s*)(#[A-Za-z_]*)/.exec(line);
  if (pre) {
    push(pre[1], "plain");
    push(pre[2], "pre");
    i = pre[0].length;
    const inc = /\s*([<"])/.exec(line.slice(i));
    if (pre[2] === "#include" && inc?.index === 0) {
      const open = inc[1];
      const close = open === "<" ? ">" : '"';
      const end = line.indexOf(close, i + inc[0].length);
      if (end >= 0) {
        push(line.slice(i, end + 1), "str");
        i = end + 1;
      }
    }
  }

  while (i < line.length) {
    const ch = line[i];
    if (ch === "/" && line[i + 1] === "/") {
      push(line.slice(i), "com");
      break;
    }
    if (ch === "/" && line[i + 1] === "*") {
      const end = line.indexOf("*/", i + 2);
      if (end < 0) {
        push(line.slice(i), "com");
        break;
      }
      push(line.slice(i, end + 2), "com");
      i = end + 2;
      continue;
    }
    if (ch === '"' || ch === "'") {
      let j = i + 1;
      while (j < line.length) {
        if (line[j] === "\\") { j += 2; continue; }
        if (line[j] === ch) { j++; break; }
        j++;
      }
      push(line.slice(i, j), "str");
      i = j;
      continue;
    }
    if (DIGIT.test(ch) || (ch === "." && DIGIT.test(line[i + 1] ?? ""))) {
      const m = /^(?:0[xX][0-9a-fA-F]+|0[bB][01]+|[0-9]+(?:\.[0-9]*)?(?:[eE][+-]?[0-9]+)?)(?:[uUlLfF]+)?/.exec(line.slice(i));
      const text = m ? m[0] : ch;
      push(text, "num");
      i += text.length;
      continue;
    }
    if (ID_START.test(ch)) {
      let j = i + 1;
      while (j < line.length && ID_PART.test(line[j])) j++;
      const word = line.slice(i, j);
      push(word, LITERALS.has(word) ? "lit" : KEYWORDS.has(word) ? "kw" : TYPES.has(word) ? "type" : "plain");
      i = j;
      continue;
    }
    if (/\s/.test(ch)) {
      let j = i + 1;
      while (j < line.length && /\s/.test(line[j])) j++;
      push(line.slice(i, j), "plain");
      i = j;
      continue;
    }
    push(ch, "plain");
    i++;
  }
  return out;
}
