"use client";

import { PresetSettings } from "@/components/preset-settings";
import { WorkspacePage } from "@/components/workspace-page";

export default function AssistantPage() {
  return (
    <WorkspacePage current="assistant" adminOnly>
      {(workspace) => <PresetSettings id={workspace.id} />}
    </WorkspacePage>
  );
}
