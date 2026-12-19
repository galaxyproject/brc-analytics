import {
  type RefObject,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";

/**
 * A box's held height, and what holds it.
 */
export interface HeldHeight {
  // Hold the box at its content's current height; call it just before the
  // content changes.
  hold: () => void;
  // The height the box keeps while held.
  minHeight?: number;
  // The content whose height is held.
  ref: RefObject<HTMLDivElement | null>;
}

/**
 * Keep a box as tall as its content across a change of that content, until
 * the new content is at least as tall again. If the new content stays
 * shorter, the box keeps the space until the next change.
 * @returns The ref for the content, the box's held height, and the hold.
 */
export function useHeldHeight(): HeldHeight {
  const ref = useRef<HTMLDivElement>(null);
  const [minHeight, setMinHeight] = useState<number>();
  const hold = useCallback((): void => {
    const height = ref.current?.offsetHeight;
    // A change before the last one has caught up measures content that is
    // still loading; keep the taller height.
    setMinHeight((held) =>
      height === undefined ? held : Math.max(held ?? 0, height)
    );
  }, []);
  useEffect(() => {
    const content = ref.current;
    if (minHeight === undefined || !content) return;
    const observer = new ResizeObserver(() => {
      if (content.offsetHeight >= minHeight) setMinHeight(undefined);
    });
    observer.observe(content);
    return (): void => observer.disconnect();
  }, [minHeight]);
  return { hold, minHeight, ref };
}
