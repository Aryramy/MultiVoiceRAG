"use client";

import { Chat } from "@/components/chat";
import { WorkspacePage } from "@/components/workspace-page";

export default function ChatPage() {
  return (
    <WorkspacePage current="chat">
      {(workspace) => <Chat id={workspace.id} />}
    </WorkspacePage>
  );
}
