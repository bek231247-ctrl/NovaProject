"""Готовые детали для 3D-печати: размеры задаёт пользователь, остальное считает и проверяет код.

Все размеры в миллиметрах, модель стоит на столе (низ на Z=0). Тела строит manifold3d, поэтому сетка всегда замкнута.
"""
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
from manifold3d import CrossSection, Manifold

BED = (256.0, 256.0, 256.0)  # стол Bambu Lab P1, X1 и A1
PLA_DENSITY = 1.24
SEGMENTS = 64

THROUGH = {"M2": 2.4, "M2.5": 2.9, "M3": 3.4, "M4": 4.5, "M5": 5.5, "M6": 6.6, "M8": 9.0}  # винт проходит свободно
THREAD = {"M2.5": 2.1, "M3": 2.6}  # винт сам режет резьбу в пластике
# Плата: длина, ширина, стоит ли USB по центру короткой стороны
BOARDS = {
    "esp32": ("ESP32 DevKit", 55.0, 28.5, True), "nano": ("Arduino Nano", 45.0, 18.5, True),
    "uno": ("Arduino Uno", 68.6, 53.4, False), "rpi4": ("Raspberry Pi 4", 85.0, 56.0, False),
}
USB = {"type-c": (12.0, 7.0), "micro": (11.5, 8.0), "usb-b": (13.0, 12.0)}  # вырез под корпус штекера, не под гнездо
BEARINGS = {"608": (8, 22, 7), "623": (3, 10, 4), "624": (4, 13, 5), "625": (5, 16, 5), "6000": (10, 26, 8), "6001": (12, 28, 8)}


class NeedInfo(ValueError):
    """Не хватает размера, который нельзя угадать, или размеры противоречат друг другу."""


@dataclass
class Param:
    key: str
    label: str
    default: Any
    lo: float = 0
    hi: float = 0
    options: Tuple[str, ...] = ()
    whole: bool = False


@dataclass
class Part:
    title: str
    params: List[Param]
    build: Callable[[Dict[str, Any], List[str]], List[Manifold]]
    needs: Tuple[Tuple[str, ...], ...] = ()  # нужен хотя бы один параметр из каждой группы


@dataclass
class Result:
    part: str
    params: Dict[str, Any]
    solid: Manifold
    size: Tuple[float, ...]
    grams: float
    notes: List[str] = field(default_factory=list)
    assumed: List[str] = field(default_factory=list)


# --- Кирпичики ---
def _box(x: float, y: float, z: float, at: Tuple[float, float, float]) -> Manifold:
    """Брусок: at это центр по X и Y и низ по Z."""
    return Manifold.cube([x, y, z], False).translate([at[0] - x / 2, at[1] - y / 2, at[2]])


def _hole(d: float, length: float, at: Tuple[float, float, float], axis: str = "z") -> Manifold:
    """Стержень с центром в at вдоль оси: его вычитают, чтобы получить отверстие."""
    rod = Manifold.cylinder(length, d / 2, d / 2, SEGMENTS, True)
    if axis == "x":
        rod = rod.rotate([0, 90, 0])
    elif axis == "y":
        rod = rod.rotate([90, 0, 0])
    return rod.translate(list(at))


def _rect(x0: float, y0: float, x1: float, y1: float) -> CrossSection:
    return CrossSection.square([x1 - x0, y1 - y0]).translate([x0, y0])


def _circle(r: float, x: float = 0, y: float = 0) -> CrossSection:
    return CrossSection.circle(r, SEGMENTS).translate([x, y])


def _rounded(w: float, d: float, r: float) -> CrossSection:
    r = max(0.0, min(r, w / 2 - 0.1, d / 2 - 0.1))
    base = CrossSection.square([w - 2 * r, d - 2 * r], True)
    return base.offset(r, quality=SEGMENTS) if r else base


def _fillet(shape: CrossSection, r: float) -> CrossSection:
    """Скругляет внутренние углы: там деталь ломается чаще всего."""
    return shape.offset(r, quality=SEGMENTS).offset(-r, quality=SEGMENTS)


def _union(items: List[Manifold]) -> Manifold:
    solid = items[0]
    for item in items[1:]:
        solid = solid + item
    return solid


# --- Детали ---
def _case(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    board = BOARDS.get(p["board"])
    t, usb = p["wall"], USB.get(p["usb"])
    if board:
        for key, size in (("width", board[1]), ("depth", board[2])):
            if p[key] and p[key] < size + 1:
                notes.append(f"{board[0]} не помещалась, поэтому увеличил внутренний размер до {size + 2:g} мм.")
            if p[key] < size + 1:
                p[key] = size + 2
    w, d = p["width"], p["depth"]
    rail = 3.0 if board else 0.0
    usb_z = 0.0
    if usb:
        if usb[0] > d - 2:
            raise NeedInfo(f"Вырез под USB {usb[0]:g} мм не помещается в стенку {d:g} мм. Увеличь глубину")
        usb_z = max(t + rail + 1.6 + (5.5 if p["usb"] == "usb-b" else 1.6), t + usb[1] / 2 + 0.5)
        need = usb_z + usb[1] / 2 + 4 - t
        if p["height"] < need:
            p["height"] = math.ceil(need)
            notes.append(f"Поднял внутреннюю высоту до {p['height']:g} мм, иначе вырез под USB упирался в крышку.")
        if board and not board[3]:
            notes.append(f"У {board[0]} разъём не по центру платы. Измерь его и задай сдвиг выреза.")
    h = p["height"]

    shift, r, pilot = 2.1, 4.0, THREAD[p["screw"]]
    corners = [(sx * (w / 2 + shift), sy * (d / 2 + shift)) for sx in (-1, 1) for sy in (-1, 1)]
    outline = _rounded(w + 2 * t, d + 2 * t, t)
    if p["lid"]:
        for x, y in corners:
            outline = outline + _circle(r, x, y)
    body = outline.extrude(t + h)
    if p["ears"]:
        edge = d / 2 + t
        ears = _rect(-8, -edge - 14, 8, edge + 14) - _circle(2.25, 0, edge + 8) - _circle(2.25, 0, -edge - 8)
        body = body + ears.extrude(max(t, 3))
    body = body - _box(w, d, h + 1, (0, 0, t))
    if board:
        y = max(3.0, board[2] / 2 - 6)
        body = body + _box(w - 12, 2, rail, (0, y, t)) + _box(w - 12, 2, rail, (0, -y, t))
        notes.append("Размеры плат у разных продавцов отличаются на 1–3 мм: измерь свою до печати.")
    if usb:
        edge = d / 2 - usb[0] / 2 - 1
        y = max(-edge, min(edge, p["usb_shift"]))
        if y != p["usb_shift"]:
            notes.append(f"Сдвиг выреза уменьшил до {y:g} мм, чтобы он не задел угол.")
            p["usb_shift"] = y
        body = body - _box(4 * t, usb[0], usb[1], (-w / 2 - t / 2, y, usb_z - usb[1] / 2))
    if p["vents"]:
        count = int((w - 16) // 5) if h >= 12 else 0
        if count < 1:
            notes.append("Щели для воздуха не поместились.")
        for i in range(count):
            x = (i - (count - 1) / 2) * 5
            if p["ears"] and abs(x) < 9:
                continue  # над ушками щели не нужны: их закроет стена
            body = body - _box(2, d + 8 * t, h * 0.45, (x, 0, t + h * 0.3))
    if not p["lid"]:
        return [body]

    depth = min(h, 12.0)
    for x, y in corners:
        body = body - _hole(pilot, 2 * depth, (x, y, t + h))
    lip = _rounded(w - 0.6, d - 0.6, 0.5) - _rounded(w - 3.8, d - 3.8, 0.5)
    lid = outline.extrude(t) + lip.extrude(3).translate([0, 0, t])
    for x, y in corners:
        lid = lid - _hole(THROUGH[p["screw"]], 4 * t, (x, y, 0))
    # Крышка ложится рядом, гладкой стороной на стол
    b, c = body.bounding_box(), lid.bounding_box()
    if b[3] - b[0] <= b[4] - b[1]:
        lid = lid.translate([b[3] - c[0] + 6, 0, 0])
    else:
        lid = lid.translate([0, b[4] - c[1] + 6, 0])
    length = math.ceil(t) + (8 if depth >= 10 else max(3, int(depth) - 1))
    notes.append(f"Крышка лежит рядом. Нужны 4 винта {p['screw']} длиной около {length} мм, они сами нарежут резьбу в пластике.")
    return [body, lid]


def _bracket(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    w, d, h, t, hole = p["width"], p["depth"], p["height"], p["wall"], p["hole"]
    margin = hole / 2 + 3
    if w < 2 * margin:
        w = p["width"] = 2 * margin
        notes.append(f"Увеличил ширину до {w:g} мм, иначе вокруг отверстия оставалось мало пластика.")
    for key in ("depth", "height"):
        if p[key] < t + 2 * margin:
            p[key] = math.ceil(t + 2 * margin)
            notes.append(f"Удлинил полку до {p[key]:g} мм, иначе отверстие не помещалось.")
    d, h = p["depth"], p["height"]
    two = w >= 4 * margin + t
    if p["rib"] and not two:
        p["rib"] = False
        notes.append(f"Ребро не поместилось рядом с отверстием: нужна ширина от {4 * margin + t:g} мм.")
    solid = _fillet(_rect(0, 0, d, t) + _rect(0, 0, t, h), min(2.0, t / 2)).extrude(w)
    solid = solid.rotate([90, 0, 90]).translate([-w / 2, 0, 0])  # профиль в YZ, ширина по X
    if p["rib"]:
        leg = min(d, h) - 1
        tri = CrossSection([[(t / 2, t / 2), (leg, t / 2), (t / 2, leg)]]).extrude(t)
        solid = solid + tri.rotate([90, 0, 90]).translate([-t / 2, 0, 0])
    for x in ([-(w / 2 - margin), w / 2 - margin] if two else [0]):
        solid = solid - _hole(hole, 6 * t, (x, (d + t) / 2, 0)) - _hole(hole, 6 * t, (x, 0, (h + t) / 2), "y")
    notes.append("Под нагрузкой печатай уголок на боку: вдоль слоёв он гораздо прочнее.")
    return [solid]


def _hook(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    w, h, reach, t, hole = p["width"], p["height"], p["reach"], p["wall"], p["hole"]
    tip = max(10.0, reach * 0.4)
    need = t + tip + 4 * hole + 16
    if h < need:
        h = p["height"] = math.ceil(need)
        notes.append(f"Увеличил высоту до {h:g} мм, иначе кончик крючка мешал бы отвёртке.")
    if w < 2 * hole + 4:
        w = p["width"] = 2 * hole + 4
        notes.append(f"Увеличил ширину до {w:g} мм, иначе вокруг отверстия оставалось мало пластика.")
    shape = _rect(0, 0, t, h) + _rect(0, 0, 2 * t + reach, t) + _rect(t + reach, 0, 2 * t + reach, t + tip)
    solid = _fillet(shape, min(4.0, reach / 3)).extrude(w)
    sink = min(hole / 2, t / 2)
    for y in (h - hole - 4, t + tip + hole + 4):
        solid = solid - _hole(hole, 4 * t, (0, y, w / 2), "x")
        # Потай под головку винта, расширяется наружу
        cone = Manifold.cylinder(sink + 0.01, hole / 2, hole / 2 + sink, SEGMENTS).rotate([0, 90, 0])
        solid = solid - cone.translate([t - sink, y, w / 2])
    notes.append("Печатай лёжа, как показано: так слои идут вдоль крючка и он не отломится.")
    return [solid]


def _clamp(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    r, t, w, hole = p["diameter"] / 2 + 0.2, p["wall"], p["width"], p["hole"]
    if w < hole + 5:
        w = p["width"] = hole + 5
        notes.append(f"Увеличил ширину до {w:g} мм, иначе отверстие прорезало бы край.")
    wing = hole * 2 + 5
    outer = _circle(r + t, 0, r) + _rect(-r - t, 0, r + t, r) + _rect(-r - t - wing, 0, r + t + wing, t)
    outer = _fillet(outer, min(3.0, t)) ^ _rect(-900, 0, 900, 900)
    solid = (outer - _circle(r, 0, r) - _rect(-r, -1, r, r)).extrude(w)
    for side in (-1, 1):
        solid = solid - _hole(hole, 6 * t, (side * (r + t + wing / 2 + 1), 0, w / 2), "y")
    notes.append("Зазор на трубу 0,4 мм. Печатай лёжа, как показано.")
    return [solid]


def _standoff(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    if p["outer"] < p["hole"] + 2.4:
        p["outer"] = round(p["hole"] + 2.4, 1)
        notes.append(f"Увеличил наружный диаметр до {p['outer']:g} мм, чтобы стенка была не тоньше 1,2 мм.")
    r = p["outer"] / 2
    shape = CrossSection.circle(r / math.cos(math.pi / 6), 6) if p["hex"] else _circle(r)
    return [(shape - _circle(p["hole"] / 2)).extrude(p["height"])]


def _gear_shape(module: float, teeth: int) -> CrossSection:
    """Эвольвентный профиль: угол зацепления 20°, боковой зазор 0,1 мм."""
    angle = math.radians(20)
    pitch, tip, root = module * teeth / 2, module * (teeth + 2) / 2, module * (teeth - 2.5) / 2
    base = pitch * math.cos(angle)
    start = max(base, root)

    def half(r: float) -> float:
        """Половина угловой толщины зуба на радиусе r."""
        a = math.acos(min(1.0, base / r))
        return math.pi / (2 * teeth) - 0.05 / pitch + (math.tan(angle) - angle) - (math.tan(a) - a)

    radii = [start + (tip - start) * i / 8 for i in range(9)]
    side = [(root, half(start))] + [(r, max(half(r), 0.002)) for r in radii]
    points = []
    for n in range(teeth):
        c = 2 * math.pi * n / teeth
        points += [(r * math.cos(c - a), r * math.sin(c - a)) for r, a in side]
        points += [(r * math.cos(c + a), r * math.sin(c + a)) for r, a in reversed(side)]
    return CrossSection([points])


def _gear(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    m, z = p["module"], p["teeth"]
    root = m * (z - 2.5)
    if p["bore"] > root - 3:
        raise NeedInfo(f"Отверстие {p['bore']:g} мм слишком большое: до впадин зубьев всего {root:.1f} мм. Увеличь модуль или число зубьев")
    if z < 17:
        notes.append("Меньше 17 зубьев: ножка зуба тонкая, большую нагрузку шестерня не выдержит.")
    if m < 1:
        notes.append("Модуль меньше 1 обычным соплом 0,4 мм печатается грубо.")
    notes.append(
        f"Делительный диаметр {m * z:g} мм. Расстояние между осями пары: {m:g} × (зубья первой + зубья второй) / 2. "
        "Модуль у пары должен совпадать."
    )
    return [(_gear_shape(m, z) - _circle(p["bore"] / 2 + 0.1)).extrude(p["thickness"])]


def _knob(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    d, h, shaft = p["diameter"], p["height"], p["shaft"]
    if d < shaft + 6:
        d = p["diameter"] = shaft + 6
        notes.append(f"Увеличил диаметр ручки до {d:g} мм, чтобы вокруг вала осталась стенка 3 мм.")
    shape = _circle(d / 2)
    count = max(8, int(math.pi * d / 5))
    for i in range(count):
        a = 2 * math.pi * i / count
        shape = shape - _circle(0.9, d / 2 * math.cos(a), d / 2 * math.sin(a))
    socket = _circle(shaft / 2 + 0.1)
    if p["flat"]:
        cut = min(1.5, shaft / 4)
        socket = socket ^ _rect(-shaft, -shaft, shaft / 2 - cut + 0.1, shaft)
        notes.append(f"Посадка под вал с лыской: толщина вала по лыске {shaft - cut:g} мм.")
    return [shape.extrude(h) - socket.extrude(h - 1).translate([0, 0, -1])]


def _upright(width: float, height: float, base: float, t: float, hole: float) -> Manifold:
    """Вертикальная площадка на основании с двумя рёбрами по краям."""
    solid = _box(width, t, height, (0, t / 2, 0)) + _box(width, base, t, (0, base / 2, 0))
    tri = CrossSection([[(0, 0), (base, 0), (base, t), (t, height), (0, height)]]).extrude(4).rotate([90, 0, 90])
    solid = solid + tri.translate([-width / 2, 0, 0]) + tri.translate([width / 2 - 4, 0, 0])
    for side in (-1, 1):
        solid = solid - _hole(hole, 2 * t, (side * (width / 2 - 4 - hole), base - hole - 2, t))
    return solid


def _nema17(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    t = p["wall"]
    axis = t + 22.5
    solid = _upright(52, axis + 23, p["base"], t, p["hole"]) - _hole(22.6, 4 * t, (0, 0, axis), "y")
    for x in (-15.5, 15.5):
        for z in (-15.5, 15.5):
            solid = solid - _hole(3.4, 4 * t, (x, 0, axis + z), "y")
    notes.append(
        f"NEMA 17: отверстия 31×31 мм под M3, бурт 22 мм. Ось вала на высоте {axis:g} мм. "
        "Основание прикрути раньше мотора: он закроет винты."
    )
    return [solid]


def _servo(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    t = p["wall"]
    z = t + 12.3
    solid = _upright(44, z + 12, p["base"], t, p["hole"]) - _box(23.2, 4 * t, 12.6, (0, 0, z - 6.3))
    for x in (-14, 14):
        solid = solid - _hole(2.0, 4 * t, (x, 0, z), "y")
    notes.append("Окно под SG90 или MG90S: 23,2×12,6 мм, винты через 28 мм. У копий размер гуляет на 0,5 мм, измерь свой.")
    return [solid]


def _bearing(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    inner, outer, thick = BEARINGS[p["bearing"]]
    side, floor = outer + 2 * (p["hole"] + 5), 2.0
    solid = _rounded(side, side, 4).extrude(thick + floor)
    solid = solid - _circle(outer / 2 + 0.08).extrude(thick + 1).translate([0, 0, floor])
    solid = solid - _hole((inner + outer) / 2, 20, (0, 0, 0))  # дно держит только наружное кольцо
    place = side / 2 - p["hole"] / 2 - 2.5
    for x in (-place, place):
        for y in (-place, place):
            solid = solid - _hole(p["hole"], 60, (x, y, 0))
    notes.append(f"Подшипник {p['bearing']}: {inner}×{outer}×{thick} мм, посадка плотная. Если не входит, увеличь отверстия в слайсере на 0,05–0,1 мм.")
    return [solid]


def _stand(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    t, a, h, gap = p["wall"], math.radians(p["angle"]), p["height"], p["gap"]
    foot = t + gap
    length = max(foot + h * math.cos(a) + t + 10, 70)
    heel = foot + t * math.sin(a)  # задняя грань спинки у стола
    back = _rect(0, 0, h, t).rotate(p["angle"]).translate([heel, 0])
    s = 0.6 * h
    x, y = heel + s * math.cos(a), s * math.sin(a)
    brace = CrossSection([[(length - 1.3 * t, 0), (length, 0), (x, y), (x - 0.5 * t, y - t)]])
    shape = (_rect(0, 0, length, t) + _rect(0, 0, t, t + 12) + back + brace) ^ _rect(0, 0, 999, 999)
    notes.append("Печатай на боку, как показано: поддержки не нужны.")
    return [_fillet(shape, 1.5).extrude(p["width"])]


def _tray(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    w, d, h, t, cols, rows = p["width"], p["depth"], p["height"], p["wall"], p["cols"], p["rows"]
    cw, cd = (w - t * (cols + 1)) / cols, (d - t * (rows + 1)) / rows
    if min(cw, cd) < 8:
        raise NeedInfo(f"Ячейки получаются {cw:.0f}×{cd:.0f} мм, это слишком мало. Уменьши их число или увеличь размер")
    solid = _rounded(w, d, 3).extrude(h)
    cell = _rounded(cw, cd, 2).extrude(h)
    for i in range(cols):
        for j in range(rows):
            solid = solid - cell.translate([(i - (cols - 1) / 2) * (cw + t), (j - (rows - 1) / 2) * (cd + t), max(1.2, t)])
    notes.append(f"Ячейка внутри {cw:.0f}×{cd:.0f} мм.")
    return [solid]


def _plate(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    w, d, hole, cols, rows = p["width"], p["depth"], p["hole"], p["cols"], p["rows"]
    shape = _rounded(w, d, p["radius"])
    if hole and cols and rows:
        margin = hole / 2 + 3
        if min(w, d) < 2 * margin:
            raise NeedInfo(f"Отверстие {hole:g} мм не помещается в пластину {w:g}×{d:g} мм")
        step = [(size - 2 * margin) / (n - 1) if n > 1 else 0 for size, n in ((w, cols), (d, rows))]
        if any(n > 1 and s < hole + 2 for n, s in zip((cols, rows), step)):
            raise NeedInfo("Отверстия налезают друг на друга. Уменьши их число или диаметр")
        for i in range(cols):
            for j in range(rows):
                shape = shape - _circle(hole / 2, (i - (cols - 1) / 2) * step[0], (j - (rows - 1) / 2) * step[1])
        if cols > 1 and rows > 1:
            notes.append(f"Между центрами отверстий {step[0]:g} и {step[1]:g} мм.")
    return [shape.extrude(p["thickness"])]


def _coupler(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    s1, s2, outer, h = p["shaft1"], p["shaft2"], p["outer"], p["height"]
    if outer < max(s1, s2) + 4.5:
        raise NeedInfo(
            f"Наружный диаметр {outer:g} мм мал для валов {s1:g} и {s2:g} мм "
            f"(нужно хотя бы {max(s1, s2) + 4.5:g} мм)."
        )
    r_out = outer / 2
    solid = Manifold.cylinder(h, r_out, r_out, SEGMENTS, False)
    half = h / 2
    solid = solid - _hole(s1 + 0.25, half + 1.02, (0, 0, half / 2 - 0.5), "z")
    solid = solid - _hole(s2 + 0.25, half + 1.02, (0, 0, 1.5 * half + 0.5), "z")
    if p["set_screw"]:
        for z in (0.25 * h, 0.75 * h):
            solid = solid - _hole(2.6, r_out + 2.0, (r_out / 2 + 0.5, 0, z), "x")
        notes.append("Два радиальных отверстия Ø2,6 мм под стопорные винты M3 (самонарезание).")
    notes.append(f"Посадка валов с зазором 0,25 мм: {s1:g} мм (низ) и {s2:g} мм (верх).")
    return [solid]


def _battery18650(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    cells, t, hole = int(p["cells"]), p["wall"], p["hole"]
    cw, cl, h = 19.2, 69.0, 15.0
    floor = max(2.0, t)
    total_w = cells * cw + (cells + 1) * t
    total_d = cl + 2 * t
    solid = _rounded(total_w, total_d, min(3.0, t)).extrude(floor + h)
    for i in range(cells):
        cx = (i - (cells - 1) / 2) * (cw + t)
        solid = solid - _rounded(cw, cl, 2.0).extrude(h + 2.0).translate([cx, 0, floor])
        for sy in (-1, 1):
            solid = solid - _box(6.0, t * 4.0, 9.0, (cx, sy * (cl / 2 + t / 2), floor + h - 8.0))
            solid = solid - _hole(hole, floor * 4.0, (cx, sy * 18.0, 0), "z")
    notes.append(
        f"Под {cells}× 18650 (отсек 19,2×69 мм, высота стенок 15 мм). "
        "На торцах вырезы 6×8 мм под контакты и провода."
    )
    return [solid]


def _hcsr04(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    t, base, hole = p["wall"], p["base"], p["hole"]
    min_base = t + hole + 3.0
    if base < min_base:
        base = p["base"] = math.ceil(min_base)
        notes.append(f"Увеличил основание до {base:g} мм, чтобы крепёжные отверстия не задевали стенку.")
    z_mid = t + 14.0
    solid = _upright(52.0, t + 28.0, base, t, hole)
    for x in (-13.0, 13.0):
        solid = solid - _hole(16.5, 4.0 * t, (x, 0, z_mid), "y")
    notes.append("Два отверстия Ø16,5 мм с шагом 26 мм под ультразвуковые излучатели HC-SR04.")
    return [solid]


def _oled(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    t, base, hole = p["wall"], p["base"], p["hole"]
    min_base = t + hole + 3.0
    if base < min_base:
        base = p["base"] = math.ceil(min_base)
        notes.append(f"Увеличил основание до {base:g} мм, чтобы крепёжные отверстия не задевали стенку.")
    width, height, rib_w = 34.0, t + 34.0, 2.5
    solid = _box(width, t, height, (0, t / 2, 0)) + _box(width, base, t, (0, base / 2, 0))
    tri = CrossSection([[(0, 0), (base, 0), (base, t), (t, height), (0, height)]]).extrude(rib_w).rotate([90, 0, 90])
    solid = solid + tri.translate([-width / 2, 0, 0]) + tri.translate([width / 2 - rib_w, 0, 0])
    for side in (-1, 1):
        solid = solid - _hole(hole, 2.0 * t, (side * (width / 2 - rib_w - hole / 2 - 2.0), base - hole / 2 - 2.5, t))
    z_mid = t + 17.0
    solid = solid - _box(24.0, 4.0 * t, 13.0, (0, 0, z_mid - 6.5))
    for x in (-11.75, 11.75):
        for dz in (-11.75, 11.75):
            solid = solid - _hole(2.4, 4.0 * t, (x, 0, z_mid + dz), "y")
    notes.append("Окно 24×13 мм под экран OLED 0,96″ и 4 отверстия Ø2,4 мм (M2) с шагом 23,5×23,5 мм.")
    return [solid]


def _clip(p: Dict[str, Any], notes: List[str]) -> List[Manifold]:
    d_in = p["diameter"] + 0.3
    r_in = d_in / 2
    t = p["wall"]
    count = int(p["count"])
    h = p["height"]
    hole = p["hole"]
    if h < hole + 3.0:
        h = p["height"] = math.ceil(hole + 3.0)
        notes.append(f"Увеличил высоту до {h:g} мм, чтобы вокруг крепёжных отверстий остался запас пластика.")
    r_out = r_in + t
    step = d_in + t
    span = (count - 1) * step + 2.0 * r_out
    ear = hole + 6.0
    shape = _rect(-(span / 2 + ear), 0, span / 2 + ear, t)
    xs = [(i - (count - 1) / 2) * step for i in range(count)]
    for cx in xs:
        shape = shape + _circle(r_out, cx, t + r_in) + _rect(cx - r_out, t, cx + r_out, t + r_in)
    open_w = 0.78 * p["diameter"]
    for cx in xs:
        shape = shape - _circle(r_in, cx, t + r_in)
        shape = shape - _rect(cx - open_w / 2, t + r_in, cx + open_w / 2, t + 2.0 * r_out + 5.0)
    solid = shape.extrude(h)
    for side in (-1, 1):
        solid = solid - _hole(hole, 4.0 * t, (side * (span / 2 + ear / 2), t / 2, h / 2), "y")
    notes.append(f"{count} канал(ов) Ø{d_in:g} мм (зазор 0,3 мм), прорезь {open_w:.1f} мм. Печатай без поддержек.")
    return [solid]


def _screw_hole() -> Param:
    return Param("hole", "Отверстие под винт", 4.5, 1.5, 12)


PARTS: Dict[str, Part] = {
    "case": Part("Корпус для платы с крышкой", [
        Param("board", "Плата", "none", options=("none", *BOARDS)),
        Param("width", "Ширина внутри", 0, 15, 230), Param("depth", "Глубина внутри", 0, 15, 230),
        Param("height", "Высота внутри", 25, 5, 200), Param("wall", "Стенка", 2.4, 1.2, 6),
        Param("usb", "Вырез под USB", "none", options=("none", *USB)), Param("usb_shift", "Сдвиг выреза", 0, -100, 100),
        Param("lid", "Крышка на винтах", True), Param("screw", "Винты крышки", "M3", options=tuple(THREAD)),
        Param("vents", "Щели для воздуха", False), Param("ears", "Ушки для стены", False),
    ], _case, needs=(("width", "board"), ("depth", "board"))),
    "bracket": Part("Уголок с отверстиями", [
        Param("width", "Ширина", 40, 10, 250), Param("depth", "Полка", 40, 12, 250), Param("height", "Высота", 40, 12, 250),
        Param("wall", "Толщина", 4, 2, 15), _screw_hole(), Param("rib", "Ребро жёсткости", True),
    ], _bracket),
    "hook": Part("Настенный крючок", [
        Param("reach", "Вылет", 35, 10, 120), Param("height", "Высота", 70, 30, 250), Param("width", "Ширина", 20, 8, 80),
        Param("wall", "Толщина", 6, 3, 15), _screw_hole(),
    ], _hook),
    "clamp": Part("Хомут для трубы или кабеля", [
        Param("diameter", "Диаметр трубы", 0, 3, 150), Param("width", "Ширина", 15, 6, 80), Param("wall", "Толщина", 3.5, 2, 12), _screw_hole(),
    ], _clamp, needs=(("diameter",),)),
    "standoff": Part("Стойка или втулка", [
        Param("height", "Высота", 0, 2, 200), Param("hole", "Отверстие", 3.4, 1.5, 50), Param("outer", "Наружный диаметр", 8, 4, 80),
        Param("hex", "Шестигранник", False),
    ], _standoff, needs=(("height",),)),
    "gear": Part("Прямозубая шестерня", [
        Param("teeth", "Зубья", 0, 8, 200, whole=True), Param("module", "Модуль", 1.5, 0.5, 6),
        Param("thickness", "Толщина", 8, 2, 60), Param("bore", "Отверстие под вал", 5, 1, 100),
    ], _gear, needs=(("teeth",),)),
    "knob": Part("Ручка на вал", [
        Param("shaft", "Диаметр вала", 6, 2, 20), Param("diameter", "Диаметр ручки", 25, 10, 100), Param("height", "Высота", 16, 6, 60),
        Param("flat", "Вал с лыской", True),
    ], _knob),
    "nema17": Part("Крепление мотора NEMA 17", [
        Param("wall", "Толщина", 5, 3, 10), Param("base", "Основание", 50, 25, 120), _screw_hole(),
    ], _nema17),
    "servo": Part("Крепление сервопривода SG90", [
        Param("wall", "Толщина", 3, 2, 8), Param("base", "Основание", 25, 18, 80), Param("hole", "Отверстие под винт", 3.4, 2, 6),
    ], _servo),
    "bearing": Part("Корпус подшипника", [
        Param("bearing", "Подшипник", "608", options=tuple(BEARINGS)), Param("hole", "Отверстие под винт", 4.5, 2, 8),
    ], _bearing),
    "stand": Part("Подставка под телефон", [
        Param("width", "Ширина", 70, 30, 250), Param("height", "Высота спинки", 90, 50, 220), Param("angle", "Наклон спинки", 68, 50, 80),
        Param("gap", "Место под телефон", 13, 6, 40), Param("wall", "Толщина", 5, 3, 10),
    ], _stand),
    "tray": Part("Органайзер с ячейками", [
        Param("width", "Ширина", 160, 30, 250), Param("depth", "Глубина", 100, 30, 250), Param("height", "Высота", 40, 8, 200),
        Param("cols", "Ячеек в ряд", 3, 1, 12, whole=True), Param("rows", "Рядов", 2, 1, 12, whole=True), Param("wall", "Стенка", 1.6, 0.8, 5),
    ], _tray),
    "plate": Part("Пластина с отверстиями", [
        Param("width", "Ширина", 0, 8, 250), Param("depth", "Глубина", 0, 8, 250), Param("thickness", "Толщина", 4, 0.8, 40),
        Param("hole", "Отверстия", 4.5, 0, 60), Param("cols", "Отверстий в ряд", 2, 0, 12, whole=True), Param("rows", "Рядов", 2, 0, 12, whole=True),
        Param("radius", "Скругление углов", 4, 0, 100),
    ], _plate, needs=(("width",), ("depth",))),
    "coupler": Part("Муфта на валы", [
        Param("shaft1", "Вал 1", 5, 2, 20), Param("shaft2", "Вал 2", 8, 2, 20),
        Param("outer", "Наружный диаметр", 18, 10, 50), Param("height", "Высота", 25, 12, 80),
        Param("set_screw", "Стопорные винты", True),
    ], _coupler),
    "battery18650": Part("Держатель аккумулятора 18650", [
        Param("cells", "Ячеек", 1, 1, 4, whole=True), Param("wall", "Стенка", 2.4, 1.6, 5),
        Param("hole", "Отверстие под винт", 3.4, 2, 6),
    ], _battery18650),
    "hcsr04": Part("Крепление датчика HC-SR04", [
        Param("wall", "Толщина", 3, 2, 8), Param("base", "Основание", 25, 15, 60),
        Param("hole", "Отверстие под винт", 3.4, 2, 6),
    ], _hcsr04),
    "oled": Part("Крепление экрана OLED 0.96", [
        Param("wall", "Толщина", 3, 2, 8), Param("base", "Основание", 24, 15, 60),
        Param("hole", "Отверстие под винт", 3.4, 2, 6),
    ], _oled),
    "clip": Part("Кабельная клипса", [
        Param("diameter", "Диаметр кабеля", 6, 3, 30), Param("count", "Каналов", 3, 1, 6, whole=True),
        Param("wall", "Стенка", 2.4, 1.6, 6), Param("height", "Высота", 12, 6, 40),
        Param("hole", "Отверстие под винт", 3.4, 2, 6),
    ], _clip),
}

# --- Параметры из слов ---
_ALIASES = {
    "вал 1": "shaft1", "вал1": "shaft1", "вал 2": "shaft2", "вал2": "shaft2",
    "ячеек": "cells", "аккум": "cells", "канал": "count", "фикс": "set_screw",
    "ширин": "width", "глубин": "depth", "длин": "depth width", "высот": "height", "стенк": "wall", "толщин": "wall thickness",
    "thick": "wall thickness", "отверст": "hole bore", "вал": "shaft bore", "диаметр": "diameter outer", "зуб": "teeth",
    "модул": "module", "вылет": "reach", "плат": "board", "крышк": "lid", "винт": "screw hole", "щел": "vents", "вентил": "vents",
    "ушк": "ears", "ребр": "rib", "наклон": "angle", "подшипник": "bearing", "колон": "cols", "столбц": "cols", "ряд": "rows",
    "основан": "base", "length": "depth width", "screw": "hole", "holes": "hole", "tooth": "teeth",
}
_OPTION_WORDS = (
    (r"esp-?32", "esp32"), (r"nano|нано", "nano"), (r"uno|уно", "uno"), (r"rpi|rasp|малин|распберри", "rpi4"),
    (r"type.?\s?c|usb.?\s?c|тайп.?\s?си", "type-c"), (r"micro|микро", "micro"), (r"usb.?b", "usb-b"), (r"^(?:нет|без|no)", "none"),
)


def find_param(part: str, name: str) -> Optional[Param]:
    """Параметр по ключу или русскому слову: «стенка», «диаметр трубы»."""
    name = name.strip().lower().replace("ё", "е")
    params = {p.key: p for p in PARTS[part].params}
    if name in params:
        return params[name]
    for p in PARTS[part].params:
        if p.label.lower().replace("ё", "е") == name:
            return p
    for stem, keys in _ALIASES.items():
        if stem in name:
            for key in keys.split():
                if key in params:
                    return params[key]
    return None


def parse_value(param: Param, raw: Any) -> Any:
    """Значение параметра: «5 см», «M4», «да». Не понял: ValueError."""
    text = str(raw).strip().lower().replace(",", ".")
    if isinstance(param.default, bool):
        if re.match(r"(?:да|true|yes|1|есть|нужн|on)", text):
            return True
        if re.match(r"(?:нет|false|no|0|без|off)", text):
            return False
        raise ValueError(f"«{param.label}»: ответ да или нет")
    if param.options:
        for option in param.options:
            if text.replace("м", "m") == option.lower():
                return option
        for pattern, option in _OPTION_WORDS:
            if option in param.options and re.search(pattern, text):
                return option
        raise ValueError(f"«{param.label}»: можно {', '.join(param.options)}")
    screw = re.fullmatch(r"[mм](\d+(?:\.\d+)?)", text)
    if screw:
        key = f"M{float(screw[1]):g}"
        if key in THROUGH and param.key in ("hole", "bore"):
            return THROUGH[key]
        text = screw[1]
    number = re.match(r"([+-]?)\s*(\d+(?:\.\d+)?)", text)
    if not number:
        raise ValueError(f"«{param.label}»: нужно число")
    unit = text[number.end():].strip()
    scale = 10 if re.match(r"(?:см|cm|сант)", unit) else 1000 if re.match(r"(?:м|m)(?:етр\w*)?$", unit) else 1
    value = float(number[2]) * scale * (-1 if number[1] == "-" else 1)
    return int(round(value)) if param.whole else value


def split_options(text: Any) -> List[Tuple[str, str]]:
    """«width=70; глубина: 5 см» превращает в пары."""
    if isinstance(text, dict):
        return [(str(k), str(v)) for k, v in text.items()]
    pairs = []
    for item in re.split(r"[;\n]+|,(?!\d)\s*", str(text or "")):
        match = re.match(r"\s*[\"'{]*([^=:\"']+?)[\"']?\s*[=:]\s*[\"']?(.+?)[\"'}]*\s*$", item)
        if match:
            pairs.append((match[1], match[2]))
    return pairs


def read_params(part: str, text: Any, old: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Any], List[str]]:
    """Параметры из текста поверх прежних. При правке «+5» и «-5» меняют прежнее значение."""
    values, problems = dict(old or {}), []
    for name, raw in split_options(text):
        param = find_param(part, name)
        if not param:
            problems.append(f"Параметра «{name.strip()}» у этой детали нет, пропустил его.")
            continue
        try:
            value = parse_value(param, raw)
        except ValueError as e:
            problems.append(f"{e}. Пропустил.")
            continue
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if old is not None and number and re.match(r"\s*[+-]\s*\d", str(raw)):
            value += old.get(param.key) or param.default
        values[param.key] = value
    return values, problems


# --- Сборка и проверки ---
def _checks(bodies: List[Manifold], params: Dict[str, Any], bed: Tuple[float, float, float] = BED) -> List[str]:
    notes = []
    if any(b.is_empty() or b.volume() <= 0 for b in bodies):
        raise NeedInfo("С такими размерами деталь не получается. Проверь их")
    if any(len(b.decompose()) != 1 for b in bodies):
        raise NeedInfo("С такими размерами деталь распадается на куски. Увеличь толщину или уменьши вырезы")
    solid = _union(bodies)
    box = solid.bounding_box()
    size = [box[i + 3] - box[i] for i in range(3)]
    fits = ((size[0] <= bed[0] and size[1] <= bed[1]) or (size[1] <= bed[0] and size[0] <= bed[1])) and size[2] <= bed[2]
    if not fits:
        notes.append(
            f"Внимание: {size[0]:.0f}×{size[1]:.0f}×{size[2]:.0f} мм не помещается на стол "
            f"{bed[0]:g}×{bed[1]:g}×{bed[2]:g} мм."
        )
    if (params.get("wall") or params.get("thickness") or 99) < 1.2:
        notes.append("Стенка тоньше 1,2 мм: деталь будет хрупкой.")
    if size[2] > 4 * min(size[0], size[1]):
        notes.append("Деталь высокая и узкая: включи кайму (brim), чтобы не оторвалась от стола.")
    # Площадь граней, которые смотрят вниз положе 45° и не лежат на столе
    mesh = solid.to_mesh()
    tri = np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)].astype(float)
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = np.linalg.norm(normal, axis=1)
    hanging = (normal[:, 2] < -0.75 * area) & (tri[:, :, 2].min(axis=1) > box[2] + 0.3)
    if area[hanging].sum() / 2 > 150:
        notes.append("Есть нависающие места: проверь в слайсере, нужны ли поддержки.")
    return notes


def build(part: str, given: Dict[str, Any], bed: Tuple[float, float, float] = BED) -> Result:
    """Строит деталь: дополняет значениями по умолчанию, исправляет недопустимое и проверяет результат."""
    if part not in PARTS:
        raise NeedInfo(f"Такой детали нет. Есть: {', '.join(p.title.lower() for p in PARTS.values())}")
    spec = PARTS[part]
    missing = []
    for group in spec.needs:
        if not any(given.get(key) not in (None, 0, "none") for key in group):
            missing.append(next(p.label.lower() for p in spec.params if p.key == group[0]))
    if missing:
        extra = " или модель платы" if part == "case" else ""
        raise NeedInfo(f"Не хватает размера: {', '.join(missing)}{extra}. Назови, и я соберу деталь")
    params: Dict[str, Any] = {}
    notes: List[str] = []
    assumed: List[str] = []
    for p in spec.params:
        value = given.get(p.key)
        if value is None:
            value = p.default
            if value is True:
                assumed.append(p.label.lower())
            elif value not in (0, "none", False):
                assumed.append(f"{p.label.lower()} {value:g}" if isinstance(value, (int, float)) else f"{p.label.lower()} {value}")
        elif p.options:
            if value not in p.options:
                raise NeedInfo(f"«{p.label}»: можно {', '.join(p.options)}")
        elif not isinstance(p.default, bool):
            if not math.isfinite(float(value)):
                raise NeedInfo(f"«{p.label}»: нужно число")
            fixed = min(p.hi, max(p.lo, value))
            if fixed != value and not (value == 0 and p.default == 0):  # 0 значит «не задано»
                notes.append(f"{p.label}: {value:g} не подходит, взял {fixed:g} (можно от {p.lo:g} до {p.hi:g}).")
                value = fixed
        params[p.key] = value
    bodies = spec.build(params, notes)
    notes += _checks(bodies, params, bed=bed)
    solid = _union(bodies)
    box = solid.bounding_box()
    solid = solid.translate([-(box[0] + box[3]) / 2, -(box[1] + box[4]) / 2, -box[2]])
    size = tuple(round(box[i + 3] - box[i], 1) for i in range(3))
    return Result(part, params, solid, size, solid.volume() / 1000 * PLA_DENSITY, notes, assumed)


def inspect_stl(path: Path, bed: Tuple[float, float, float] = BED) -> Dict[str, Any]:
    """Проверяет STL/OBJ/3MF файл на пригодность к печати."""
    import trimesh

    try:
        mesh = trimesh.load(str(path), force="mesh")
    except Exception as exc:
        if path.suffix.lower() == ".3mf":
            raise ValueError("Не удалось разобрать .3mf (нужны дополнительные зависимости trimesh или конвертируй в STL).") from exc
        raise ValueError(f"Не удалось прочитать 3D-файл: {type(exc).__name__}") from exc

    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
        return {
            "size": [0.0, 0.0, 0.0],
            "triangles": 0,
            "watertight": False,
            "volume_cm3": 0.0,
            "grams_solid": 0.0,
            "fits_bed": False,
            "warnings": ["В файле нет треугольников (пустая модель)."],
        }

    ext = [float(x) for x in mesh.extents]
    w, d, h = ext[0], ext[1], ext[2]
    bx, by, bz = float(bed[0]), float(bed[1]), float(bed[2])
    fits = ((w <= bx and d <= by) or (d <= bx and w <= by)) and h <= bz
    watertight = bool(mesh.is_watertight)
    vol_cm3 = round(abs(float(mesh.volume)) / 1000.0, 2) if watertight else 0.0
    grams_solid = round(vol_cm3 * PLA_DENSITY, 1) if watertight else 0.0
    warnings: List[str] = []

    if not fits:
        warnings.append(
            f"Не помещается на стол {bx:g}×{by:g}×{bz:g} мм (размер {w:.1f}×{d:.1f}×{h:.1f} мм)."
        )
    if not watertight:
        warnings.append("Сетка не замкнута (есть дыры или вывернутые грани): в слайсере может понадобиться починка.")
    if max(w, d, h) < 2.0:
        warnings.append("Модель меньше 2 мм — возможно, файл сохранён в метрах вместо миллиметров.")
    if min(w, d) > 0 and h > 4 * min(w, d):
        warnings.append("Высокая и узкая деталь: включи кайму (brim), чтобы не оторвалась от стола.")

    tri = np.asarray(mesh.triangles, dtype=float)
    min_z = float(mesh.bounds[0][2])
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = np.linalg.norm(normal, axis=1)
    hanging = (normal[:, 2] < -0.75 * area) & (tri[:, :, 2].min(axis=1) > min_z + 0.3)
    if float(area[hanging].sum()) / 2.0 > 150.0:
        warnings.append("Есть нависающие места (>45°): проверь в слайсере, нужны ли поддержки.")

    return {
        "size": [round(w, 1), round(d, 1), round(h, 1)],
        "triangles": int(len(mesh.faces)),
        "watertight": watertight,
        "volume_cm3": vol_cm3,
        "grams_solid": grams_solid,
        "fits_bed": fits,
        "warnings": warnings,
    }


def to_stl(result: Result) -> bytes:
    import trimesh

    mesh = result.solid.to_mesh()
    return trimesh.Trimesh(np.asarray(mesh.vert_properties)[:, :3], np.asarray(mesh.tri_verts), process=False).export(file_type="stl")


def catalog() -> List[Dict[str, Any]]:
    """Описание деталей для формы на странице."""
    return [
        {"key": key, "title": part.title, "params": [
            {"key": p.key, "label": p.label, "default": p.default, "min": p.lo, "max": p.hi, "options": list(p.options),
             "step": 1 if p.whole else 0.5, "required": any(p.key in g for g in part.needs)} for p in part.params]}
        for key, part in PARTS.items()
    ]
