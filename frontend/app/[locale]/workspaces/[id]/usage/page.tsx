"use client";

import { UsageView } from "@/components/activity";
import { WorkspacePage } from "@/components/workspace-page";

export default function UsagePage() {
  return (
    <WorkspacePage current="usage" adminOnly>
      {(workspace) => <UsageView id={workspace.id} />}
    </WorkspacePage>
  );
}
