import type { EmptyConversationProps } from "@repo/shared/views/AssistantView/types";

export interface ExampleCategory {
  label: string;
  queries: string[];
}

export interface Props extends EmptyConversationProps {
  className?: string;
}
