"use client";

import { ChatSettings } from "@/components/chat-settings";
import { ProviderSettings } from "@/components/providers";
import { VoiceSettings } from "@/components/voice-settings";
import { WorkspacePage } from "@/components/workspace-page";

export default function SettingsPage() {
  return (
    <WorkspacePage current="settings" adminOnly>
      {(workspace) => (
        <>
          <ProviderSettings id={workspace.id} />
          <ChatSettings id={workspace.id} />
          <VoiceSettings id={workspace.id} />
        </>
      )}
    </WorkspacePage>
  );
}
