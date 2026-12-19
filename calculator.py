"""Калькулятор для модели: формулу выбирает она, считает Python. Выполняются только числа и известные функции."""
import ast
import math
import operator
import re
from typing import Any, Dict

def _safe_pow(left: Any, right: Any) -> Any:
    if abs(right) > 64 or abs(left) > 1e9:
        raise ValueError("слишком большая степень")
    return operator.pow(left, right)


_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.Pow: _safe_pow, ast.Mod: operator.mod, ast.FloorDiv: operator.floordiv,
    ast.USub: operator.neg, ast.UAdd: operator.pos,
}
_COMPARE = {
    ast.Gt: operator.gt, ast.GtE: operator.ge, ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Eq: operator.eq, ast.NotEq: operator.ne,
}
_FUNCS = {
    "sqrt": math.sqrt, "sin": lambda deg: math.sin(math.radians(deg)), "cos": lambda deg: math.cos(math.radians(deg)),
    "tan": lambda deg: math.tan(math.radians(deg)), "log": math.log, "ln": math.log, "log10": math.log10, "exp": math.exp,
    "abs": abs, "round": round, "ceil": math.ceil, "floor": math.floor, "min": min, "max": max,
    "pow": _safe_pow, "int": int, "float": float, "print": lambda x: x, "radians": math.radians, "degrees": math.degrees,
}
MAX_LENGTH = 500


def _value(node: ast.AST, names: Dict[str, float]) -> Any:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.Name) and node.id in names:
        return names[node.id]
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "math" and node.attr in ("pi", "e"):
        return names[node.attr]
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _value(node.left, names), _value(node.right, names)
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return not _value(node.operand, names)
        if type(node.op) in _OPS:
            return _OPS[type(node.op)](_value(node.operand, names))
    if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
        val: Any = None
        for v in node.values:
            val = _value(v, names)
            if (isinstance(node.op, ast.And) and not val) or (isinstance(node.op, ast.Or) and val):
                return val
        return val
    if isinstance(node, ast.IfExp):
        return _value(node.body, names) if _value(node.test, names) else _value(node.orelse, names)
    if isinstance(node, ast.Call) and not node.keywords:
        func_name = ""
        if isinstance(node.func, ast.Name):
            func_name = node.func.id
        elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "math":
            func_name = node.func.attr
        if func_name in _FUNCS:
            return _FUNCS[func_name](*(_value(a, names) for a in node.args))
    if isinstance(node, ast.Compare) and node.ops and all(type(op) in _COMPARE for op in node.ops):
        left = _value(node.left, names)
        for op, comparator in zip(node.ops, node.comparators):
            right = _value(comparator, names)
            if not _COMPARE[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.Name):
        raise ValueError(f"не задано значение «{node.id}»")
    raise ValueError("допустимы только числа, знаки действий и функции")


def evaluate(text: str) -> str:
    """Считает «V = 40*30*50/1000; t = V/6» по шагам и возвращает каждый шаг с результатом."""
    source = str(text or "").replace("^", "**").replace("×", "*").replace("·", "*").replace("÷", "/").replace("−", "-")
    source = re.sub(r"(?<=\d),(?=\d)", ".", source)
    if not source.strip() or len(source) > MAX_LENGTH:
        raise ValueError("пустое или слишком длинное выражение")
    names: Dict[str, float] = {"pi": math.pi, "e": math.e, "g": 9.81}
    lines = []
    for step in filter(None, (s.strip() for s in re.split(r"[;\n]+", source))):
        named = re.match(r"([^\W\d]\w*)\s*=(?!=)\s*(.+)", step)
        name, body = named.groups() if named else ("", step)
        result = _value(ast.parse(body.strip(), mode="eval").body, names)
        if name.isidentifier():
            names[name] = result
        lines.append(f"{name + ' = ' if name else ''}{body.strip()} = {('да' if result else 'нет') if isinstance(result, bool) else format(float(result), '.6g')}")
    return "\n".join(lines)
