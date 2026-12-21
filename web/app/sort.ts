import { useCallback, useEffect, useLayoutEffect, useRef, useState,
  type KeyboardEvent, type MouseEvent, type PointerEvent, type RefObject } from "react";
import { hideTips } from "./kit";

/* Drag sorting for the blocks of one list, used by the projects of the chat list. The grip starts it: press it and
   move a few pixels to pick the block up, let go to drop it where the others have made room. Nothing is drawn again
   while the block is in the air, only the blocks' positions are set; the new order is handed over when it is
   dropped. The keyboard does the same on the grip: Enter or Space picks the block up, the arrow keys move it,
   Enter drops it and Escape puts it back. A block gives way once the middle of the dragged one passes its own
   middle, and takes its place back the same way. */
const THRESHOLD = 5;

type Geometry = { blocks: HTMLElement[]; from: number; tops: number[]; spans: number[]; heights: number[]; size: number };
type Active = { id: string; to: number; keyboard: boolean };
type Press = { id: string; index: number; x: number; y: number; grab: number; before: number[] };

const blocksOf = (root: HTMLElement) => [...root.querySelectorAll<HTMLElement>(":scope > [data-block]")];
const others = (g: Geometry) => g.blocks.map((_, i) => i).filter((i) => i !== g.from);
/** How far the i-th block is moved while the dragged one is at `to` */
function shiftOf(g: Geometry, i: number, to: number) {
  if (to > g.from) return i > g.from && i <= to ? -g.size : 0;
  if (to < g.from) return i >= to && i < g.from ? g.size : 0;
  return 0;
}
const midOf = (g: Geometry, i: number, to: number) => g.tops[i] + g.heights[i] / 2 + shiftOf(g, i, to);
function targetFor(g: Geometry, centre: number, current: number) {
  const order = others(g);
  let to = current;
  for (let guard = 0; guard <= g.blocks.length; guard++) {
    const prev = to > 0 ? order[to - 1] : -1;
    const next = to < g.blocks.length - 1 ? order[to] : -1;
    if (next >= 0 && centre > midOf(g, next, to)) to++;
    else if (prev >= 0 && centre < midOf(g, prev, to)) to--;
    else break;
  }
  return to;
}
/** Top of the gap, in the list's own coordinates, while the dragged block is at `to` */
function gapTop(g: Geometry, to: number) {
  const order = others(g);
  let top = g.tops[0];
  for (let i = 0; i < to; i++) top += g.spans[order[i]];
  return top;
}
/** Move every block but the dragged one to where it stands while the dragged one is at `to` */
function settle(g: Geometry, to: number) {
  g.blocks.forEach((block, i) => {
    if (i === g.from) return;
    const shift = shiftOf(g, i, to);
    block.style.transform = shift ? `translateY(${shift}px)` : "";
  });
}
/** Where the blocks are, in the list's own coordinates, once the dragged one has folded its chats */
function measure(root: HTMLElement, id: string): Geometry | null {
  const blocks = blocksOf(root);
  const from = blocks.findIndex(block => block.dataset.block === id);
  if (from < 0 || blocks.length < 2) return null;
  const box = root.getBoundingClientRect();
  const tops = blocks.map(block => block.getBoundingClientRect().top);
  const heights = blocks.map(block => block.getBoundingClientRect().height);
  const gaps = tops.map((top, i) => (i > 0 ? top - tops[i - 1] - heights[i - 1] : 0));
  return { blocks, from, heights,
    tops: tops.map(top => top - box.top + root.scrollTop),
    spans: tops.map((top, i) => (i < tops.length - 1 ? tops[i + 1] - top : heights[i] + gaps[i])),
    size: from < tops.length - 1 ? tops[from + 1] - tops[from] : heights[from] + gaps[from] };
}

export function useDragSort(container: RefObject<HTMLElement | null>, commit: (id: string, to: number) => void,
                            orderKey?: string, onStale?: () => void) {
  const [active, setActive] = useState<Active | null>(null);
  const geometry = useRef<Geometry | null>(null);
  const to = useRef(0);
  // What is in progress right now, read at once; `active` is the same for drawing
  const held = useRef<Active | null>(null);
  const press = useRef<Press | null>(null);
  const pointer = useRef({ y: 0, frame: 0 });
  const swallowed = useRef(false);
  const refocus = useRef("");
  const latest = useRef(commit);
  latest.current = commit;

  /** Keep the dragged block under the pointer and work out where it lands */
  const place = useCallback(() => {
    const g = geometry.current, root = container.current;
    if (!g || !root) return;
    const box = root.getBoundingClientRect();
    // The block in the air stays within these blocks, so it does not cover the group headings around them. Where it
    // lands still follows the pointer itself, or the last place could never be reached.
    const last = g.blocks.length - 1;
    const wanted = pointer.current.y - box.top + root.scrollTop - (press.current?.grab ?? 0);
    const top = Math.max(g.tops[0], Math.min(wanted, g.tops[last] + g.heights[last] - g.heights[g.from]));
    g.blocks[g.from].style.transform = `translateY(${top - g.tops[g.from]}px)`;
    const target = targetFor(g, wanted + g.heights[g.from] / 2, to.current);
    if (target !== to.current) {
      to.current = target;
      held.current = held.current && { ...held.current, to: target };
      setActive(held.current);
    }
  }, [container]);

  useLayoutEffect(() => {
    const root = container.current;
    if (!active || !root) {
      // Dropped or put back
      geometry.current?.blocks.forEach(block => { block.style.transform = ""; block.style.transition = ""; });
      geometry.current = null;
      // A block moved from the keyboard keeps the focus on its grip, so it can be moved on
      const grip = root && refocus.current && root.querySelector<HTMLButtonElement>(`.sk-grip[data-id="${CSS.escape(refocus.current)}"]`);
      if (grip) grip.focus({ preventScroll: true });
      refocus.current = "";
      return;
    }
    let g = geometry.current;
    const picked = !g;
    if (!g) {
      // Just picked up
      g = measure(root, active.id);
      if (!g) { setActive(null); return; }
      geometry.current = g;
      to.current = g.from;
    }
    settle(g, active.to);
    if (active.keyboard) {
      g.blocks[g.from].style.transform = `translateY(${gapTop(g, active.to) - g.tops[g.from]}px)`;
      return;
    }
    // Picking up a project folds its chats, so the blocks below slid up: they slide over from where they were
    const before = press.current?.before;
    if (picked && before && before.length === g.blocks.length) {
      const viewTop = root.getBoundingClientRect().top - root.scrollTop;
      const moved = g.blocks.filter((block, i) => i !== g.from && before[i] !== g.tops[i] + viewTop);
      moved.forEach(block => {
        const i = g!.blocks.indexOf(block);
        block.style.transition = "none";
        block.style.transform = `translateY(${before[i] - (g!.tops[i] + viewTop)}px)`;
      });
      if (moved.length) requestAnimationFrame(() => {
        if (geometry.current !== g) return;
        moved.forEach(block => { block.style.transition = ""; });
        settle(g, to.current);
      });
    }
    place();
  }, [active, container, place]);

  // Near the edges of the list the pointer scrolls it, so a long list can be sorted in one go
  const dragging = active !== null, keyboard = active?.keyboard ?? false;
  useEffect(() => {
    if (!dragging) return;
    // The hover hint of the grip would otherwise follow the pointer through the whole drag
    hideTips();
    // The pointer is a closed hand over everything while the block is in the air
    document.body.classList.add("is-grabbing");
    const quiet = (event: Event) => event.stopPropagation();
    document.addEventListener("mouseover", quiet, true);
    document.addEventListener("focusin", quiet, true);
    return () => {
      document.body.classList.remove("is-grabbing");
      document.removeEventListener("mouseover", quiet, true);
      document.removeEventListener("focusin", quiet, true);
    };
  }, [dragging]);
  useEffect(() => {
    if (!dragging || keyboard) return;
    const tick = () => {
      const root = container.current;
      if (root && geometry.current) {
        const box = root.getBoundingClientRect();
        if (pointer.current.y < box.top + 40) root.scrollTop -= 8;
        else if (pointer.current.y > box.bottom - 40) root.scrollTop += 8;
        place();
      }
      pointer.current.frame = requestAnimationFrame(tick);
    };
    pointer.current.frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(pointer.current.frame);
  }, [dragging, keyboard, container, place]);

  // A queued item may have been claimed while the user held the grip.
  useLayoutEffect(() => {
    if (held.current || press.current) {
      end(false);
      onStale?.();
    }
  }, [orderKey]);

  function end(keep: boolean) {
    const g = geometry.current, current = held.current;
    // The click that ends a drag is not a click
    swallowed.current = current !== null;
    if (current) {
      if (keep && g && to.current !== g.from) latest.current(current.id, to.current);
      refocus.current = keep && current.keyboard ? current.id : "";
      held.current = null;
      setActive(null);
    }
    press.current = null;
  }

  return {
    active,
    /** Props for the grip of one block. `click` runs when the grip is clicked without dragging */
    grip(id: string, click: () => void) {
      return {
        "data-id": id,
        onPointerDown(event: PointerEvent<HTMLButtonElement>) {
          swallowed.current = false;
          if (event.button !== 0 || held.current) return;
          const root = container.current;
          const blocks = root ? blocksOf(root) : [];
          const index = blocks.findIndex(block => block.dataset.block === id);
          if (!root || index < 0) return;
          const box = blocks[index].getBoundingClientRect();
          press.current = { id, index, x: event.clientX, y: event.clientY, grab: event.clientY - box.top,
            before: blocks.map(block => block.getBoundingClientRect().top) };
          event.currentTarget.setPointerCapture(event.pointerId);
        },
        onPointerMove(event: PointerEvent<HTMLButtonElement>) {
          const p = press.current;
          if (!p || p.id !== id) return;
          if (!held.current) {
            if (Math.hypot(event.clientX - p.x, event.clientY - p.y) < THRESHOLD) return;
            to.current = p.index;
            held.current = { id, to: p.index, keyboard: false };
            setActive(held.current);
          }
          pointer.current.y = event.clientY;
          place();
        },
        onPointerUp() { if (press.current?.id === id) end(true); },
        onPointerCancel() { if (press.current?.id === id) end(false); },
        onLostPointerCapture() { if (press.current?.id === id) end(false); },
        onClick(event: MouseEvent<HTMLButtonElement>) {
          if (!swallowed.current) { click(); return; }
          swallowed.current = false;
          event.preventDefault();
          event.stopPropagation();
        },
        onKeyDown(event: KeyboardEvent<HTMLButtonElement>) {
          if (event.key === "Escape" && held.current) { event.preventDefault(); end(false); return; }
          if (held.current && event.key === "Tab") { end(false); return; }
          if (held.current && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
            // Holding an arrow moves the block on
            event.preventDefault();
            const g = geometry.current;
            const target = g ? Math.max(0, Math.min(g.blocks.length - 1, to.current + (event.key === "ArrowDown" ? 1 : -1))) : to.current;
            if (g && target !== to.current) {
              to.current = target;
              held.current = { ...held.current, to: target };
              setActive(held.current);
            }
            return;
          }
          // A held Enter or Space would otherwise pick the block up again right after dropping it
          if ((event.key !== "Enter" && event.key !== " ") || event.repeat) return;
          event.preventDefault();
          if (held.current) { end(true); return; }
          const root = container.current;
          const blocks = root ? blocksOf(root) : [];
          const index = blocks.findIndex(block => block.dataset.block === id);
          if (!root || index < 0 || blocks.length < 2) return;
          press.current = null;
          pointer.current.y = 0;
          to.current = index;
          held.current = { id, to: index, keyboard: true };
          setActive(held.current);
        },
      };
    },
  };
}
