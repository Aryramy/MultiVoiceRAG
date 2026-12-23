"use client";

import { People } from "@/components/people";
import { WorkspacePage } from "@/components/workspace-page";

export default function PeoplePage() {
  return (
    <WorkspacePage current="people" adminOnly>
      {(workspace) => <People id={workspace.id} />}
    </WorkspacePage>
  );
}
