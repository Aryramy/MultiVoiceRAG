"use client";

import { AuditLog } from "@/components/activity";
import { WorkspacePage } from "@/components/workspace-page";

export default function AuditPage() {
  return (
    <WorkspacePage current="audit" adminOnly>
      {(workspace) => <AuditLog id={workspace.id} />}
    </WorkspacePage>
  );
}
