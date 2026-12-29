"""Place nodes and shared topics, services and actions on the canvas. The result depends only on the graph."""

from __future__ import annotations

import math
from typing import NamedTuple


# A node or a channel; a passage is the slot that a long line uses to go through a column.
NODE, CHANNEL, PASSAGE = 0, 1, 2
Item = tuple
COLUMN_GAP, ROW_GAP, PASSAGE_HEIGHT = 90, 16, 10


class Box(NamedTuple):
    x: float
    y: float
    width: float
    height: float

    def moved(self, x: float, y: float) -> Box:
        return Box(self.x + x, self.y + y, self.width, self.height)


class Drawing(NamedTuple):
    boxes: dict[Item, Box]
    lines: dict[tuple[Item, Item], list[tuple[float, float]]]
    width: float
    height: float


def groups(links: list[tuple[Item, Item]]) -> list[list[tuple[Item, Item]]]:
    """Split links into groups that share no item, largest first."""
    group_of: dict[Item, list[tuple[Item, Item]]] = {}
    for link in links:
        merged = [link]
        for old in {id(group_of[item]): group_of[item] for item in link if item in group_of}.values():
            merged.extend(old)
        for item in {item for each in merged for item in each}:
            group_of[item] = merged
    unique = {id(group): sorted(group) for group in group_of.values()}
    return sorted(unique.values(), key=lambda group: (-len(group), group))


def column_numbers(links: list[tuple[Item, Item]]) -> dict[Item, int]:
    """Number the columns so that lines go to the right where possible. Nodes and channels never share a column."""
    sources: dict[Item, set[Item]] = {}
    targets: dict[Item, set[Item]] = {}
    for source, target in links:
        sources.setdefault(target, set()).add(source)
        sources.setdefault(source, set())
        targets.setdefault(source, set()).add(target)
    waiting = {item: set(found) for item, found in sources.items()}
    columns: dict[Item, int] = {}
    while waiting:
        ready = sorted(item for item, found in waiting.items() if not found)
        # Only a cycle leaves nothing ready. Starting it at a node keeps nodes and channels in alternate columns.
        for item in ready or [min(waiting, key=lambda item: (item[0], len(waiting[item]), item))]:
            columns[item] = 1 + max((columns[source] for source in sources[item] if source in columns), default=-1)
            del waiting[item]
            for target in targets.get(item, ()):
                if target in waiting:
                    waiting[target].discard(item)
    for item, found in sources.items():
        if not found:
            columns[item] = min(columns[target] for target in targets[item]) - 1
    return columns


def stack(wanted: list[float], heights: list[float]) -> list[float]:
    """Return the positions nearest to the wanted ones (least squares) that keep the order and the gaps."""
    offsets, blocks = [0.0], []
    for height in heights:
        offsets.append(offsets[-1] + height + ROW_GAP)
    for value, offset in zip(wanted, offsets):
        blocks.append((value - offset, 1))
        while len(blocks) > 1 and blocks[-2][0] >= blocks[-1][0]:
            (a, n), (b, m) = blocks[-2:]
            blocks[-2:] = [((a * n + b * m) / (n + m), n + m)]
    starts = [value for value, size in blocks for _ in range(size)]
    return [start + offset for start, offset in zip(starts, offsets)]


def layered(links: list[tuple[Item, Item]], sizes: dict[Item, tuple[float, float]]) -> Drawing:
    """Draw one connected group in columns, with lines that pass between the boxes."""
    column = column_numbers(links)
    layers: list[list[Item]] = [[] for _ in range(max(column.values()) + 1)]
    for item in sorted(column):
        layers[column[item]].append(item)
    chains, before, after = [], {}, {}
    for number, (source, target) in enumerate(links):
        first, last = sorted((source, target), key=column.__getitem__)
        passages = [(PASSAGE, number, i) for i in range(column[first] + 1, column[last])]
        for passage in passages:
            layers[passage[2]].append(passage)
        chains.append([first, *passages, last])
        for left, right in zip(chains[-1], chains[-1][1:]):
            after.setdefault(left, []).append(right)
            before.setdefault(right, []).append(left)

    def mean(values: list[float], default: float) -> float:
        return sum(values) / len(values) if values else default

    sweeps = [(layers, before), (layers[::-1], after)] * 6
    place = {item: i / len(layer) for layer in layers for i, item in enumerate(layer)}
    for ordered, neighbours in sweeps:
        for layer in ordered:
            layer.sort(key=lambda item: (mean([place[n] for n in neighbours.get(item, ())], place[item]), place[item]))
            place.update((item, i / len(layer)) for i, item in enumerate(layer))

    height = {item: sizes[item][1] if item in sizes else PASSAGE_HEIGHT for layer in layers for item in layer}
    top = {}
    for layer in layers:
        top.update(zip(layer, stack([0.0] * len(layer), [height[item] for item in layer])))
    for ordered, neighbours in sweeps:
        for layer in ordered:
            wanted = [mean([top[n] + height[n] / 2 for n in neighbours.get(item, ())], top[item] + height[item] / 2)
                      - height[item] / 2 for item in layer]
            top.update(zip(layer, stack(wanted, [height[item] for item in layer])))

    lowest, x, boxes = min(top.values()), 0.0, {}
    for layer in layers:
        width = max(sizes[item][0] for item in layer if item in sizes)
        boxes.update((item, Box(x, round(top[item] - lowest), width, height[item])) for item in layer)
        x += width + COLUMN_GAP

    # Lines that share a side of a box are spread over it in the order of their other ends.
    sides: dict[tuple[Item, bool], list[tuple[float, int]]] = {}
    for number, chain in enumerate(chains):
        for item, neighbour, right in ((chain[0], chain[1], True), (chain[-1], chain[-2], False)):
            sides.setdefault((item, right), []).append((boxes[neighbour].y + boxes[neighbour].height / 2, number))
    port = {}
    for (item, right), found in sides.items():
        box = boxes[item]
        step = min(10, (box.height - 12) / len(found))
        for i, (_, number) in enumerate(sorted(found)):
            port[number, right] = box.y + box.height / 2 + (i - (len(found) - 1) / 2) * step
    lines = {}
    for number, (link, chain) in enumerate(zip(links, chains)):
        first, *passages, last = (boxes[item] for item in chain)
        points = [(first.x + first.width, port[number, True])]
        for box in passages:
            points += [(box.x, box.y + box.height / 2), (box.x + box.width, box.y + box.height / 2)]
        points.append((last.x, port[number, False]))
        lines[link] = points if link[0] == chain[0] else points[::-1]
    return Drawing({item: box for item, box in boxes.items() if item in sizes}, lines, x - COLUMN_GAP,
                   max(box.y + box.height for box in boxes.values()))


def shelves(sizes: list[tuple[float, float]], width: float, gap: float) -> list[tuple[float, float]]:
    """Place blocks from left to right, and start a new row when the width is used."""
    positions, x, y, row = [], 0.0, 0.0, 0.0
    for block_width, block_height in sizes:
        if x and x + block_width > width:
            x, y, row = 0.0, y + row + gap, 0.0
        positions.append((x, y))
        x, row = x + block_width + gap, max(row, block_height)
    return positions


def page_width(sizes: list[tuple[float, float]]) -> float:
    """Return a width that gives the blocks together a landscape shape."""
    area = sum(width * height for width, height in sizes)
    return max([math.sqrt(area * 2.2), *(width for width, _ in sizes)])
