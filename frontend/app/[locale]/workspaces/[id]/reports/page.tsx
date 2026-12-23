"use client";

import { Reports } from "@/components/activity";
import { WorkspacePage } from "@/components/workspace-page";

export default function ReportsPage() {
  return (
    <WorkspacePage current="reports" adminOnly>
      {(workspace) => <Reports id={workspace.id} />}
    </WorkspacePage>
  );
}
