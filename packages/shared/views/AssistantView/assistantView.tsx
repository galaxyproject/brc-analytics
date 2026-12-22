import { getConfig } from "@databiosphere/findable-ui/lib/config/config";
import type { AssistantInfoResponse } from "@repo/shared/services/api-client/types";
import { assistantAPIClient } from "@repo/shared/services/assistant-api-client";
import { useAssistantChat } from "@repo/shared/views/AssistantView/hooks/UseAssistantChat/hook";
import { useConversationKey } from "@repo/shared/views/AssistantView/hooks/UseConversationKey/hook";
import { type JSX, useEffect, useState } from "react";
import { AnalysisSetup } from "./components/AnalysisSetup/analysisSetup";
import { TabLabel as SetupTabLabel } from "./components/AnalysisSetup/components/TabLabel/tabLabel";
import { Conversation } from "./components/Conversation/conversation";
import { Layout } from "./components/Layout/layout";
import { Sidebar } from "./components/Sidebar/sidebar";
import type { Props } from "./types";
import { formatModelLabel, formatRetentionNotice } from "./utils";

export const AssistantView = ({
  initialLoganJobId,
  initialMessage,
  initialSessionId,
  introText,
  sessionKey,
  slots,
}: Props): JSX.Element => {
  const { actions, state } = useAssistantChat({
    initialLoganJobId,
    initialMessage,
    initialSessionId,
    sessionKey,
  });
  const [info, setInfo] = useState<AssistantInfoResponse | null>(null);
  // Busy with a reply, or with a conversation restoring or opening: no
  // switching conversations or editing the setup over it.
  const isBusy = state.loading || state.isRestoring;
  const { conversationKey, onNewAnalysis, onOpenConversation } =
    useConversationKey(actions);
  // Read per-site via findable-ui's getConfig rather than importing one site's
  // config, so the button can never point at another tenant's form. supportUrl
  // is an app-level field absent from the base SiteConfig type.
  const { supportUrl } = getConfig() as { supportUrl?: string };

  useEffect(() => {
    let cancelled = false;
    assistantAPIClient
      .assistantInfo()
      .then((data) => {
        if (!cancelled) setInfo(data);
      })
      .catch(() => {
        // Non-critical; disclaimer just falls back to a generic label.
      });
    return (): void => {
      cancelled = true;
    };
  }, []);

  const modelLabel = formatModelLabel(info);
  const retentionNotice = formatRetentionNotice(info);
  const disclaimer = (
    <>
      AI assistant — {modelLabel}. Your messages are sent to the model provider
      to generate a response, so avoid sharing sensitive or identifying
      information. Responses can be inaccurate; verify anything important before
      relying on it.{retentionNotice}
    </>
  );

  return (
    <Layout
      conversationKey={conversationKey}
      slotProps={{
        chat: {
          children: (
            // Keyed by conversation, so an unsent draft doesn't follow the
            // user into the next one.
            <Conversation
              key={conversationKey}
              actions={actions}
              introText={introText}
              slots={slots}
              state={state}
            />
          ),
          tabLabel: "Chat",
        },
        history: {
          children: (
            <Sidebar
              disabled={isBusy}
              disclaimer={disclaimer}
              lastSave={state.lastSave}
              onNewAnalysis={onNewAnalysis}
              onOpenConversation={onOpenConversation}
              savedAnalysisId={state.savedAnalysisId}
              sessionId={state.shownSessionId}
              supportUrl={supportUrl}
            />
          ),
          tabLabel: "History",
        },
        setup: {
          children: (
            <AnalysisSetup
              handoffUrl={state.handoffUrl}
              loading={isBusy}
              onClearField={actions.onClearField}
              schema={state.schema}
            />
          ),
          tabLabel: (
            <SetupTabLabel
              handoffUrl={state.handoffUrl}
              schema={state.schema}
            />
          ),
        },
      }}
    />
  );
};
