import type { ComponentProps } from "react";

export interface Overview {
  date: string;
  href: string;
  image?: ComponentProps<"img">;
  speaker?: string;
  target?: string;
  title: string;
}

export interface Props {
  overview?: Overview[];
}
