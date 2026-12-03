import type { ComponentProps } from "react";

export interface Overview {
  date: string;
  href: string;
  image: ComponentProps<"img">;
  target?: string;
  title: string;
}

export interface Props {
  overview?: Overview[];
}
