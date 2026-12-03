import { describe, expect, it } from "vitest";
import { pick, score } from "./tv";

const box = (left: number, top: number, w = 100, h = 40) => ({ left, top, right: left + w, bottom: top + h });

describe("пульт телевизора", () => {
  const from = box(100, 100);
  it("выбирает ближайшую кнопку в ту сторону, ряд важнее расстояния", () => {
    const boxes = [box(220, 100), box(400, 100), box(220, 300), box(0, 100)];
    expect(pick(from, boxes, "right")).toBe(0);
    expect(pick(from, boxes, "left")).toBe(3);
    expect(pick(from, boxes, "down")).toBe(2);
    expect(pick(from, boxes, "up")).toBe(-1);
  });
  it("кнопки позади и сбоку — не в ту сторону", () => {
    expect(score(from, box(0, 100), "right")).toBeNull();
    expect(score(from, box(100, 0), "down")).toBeNull();
    // в своём ряду ближе, чем в соседнем, даже если тот ближе по прямой
    expect(pick(from, [box(230, 160), box(300, 100)], "right")).toBe(1);
  });
});
