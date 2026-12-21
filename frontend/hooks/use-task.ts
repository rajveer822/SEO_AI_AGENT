"use client";
import { useEffect, useState } from "react";
import { api } from "@/services/api";
import type { Task } from "@/types";

export function useTask(taskId: string) {
  const [state, setState] = useState<{ taskId: string; task: Task } | null>(null);
  useEffect(() => {
    if (!taskId) return;
    let active = true;
    const poll = async () => {
      try {
        const next = await api<Task>(`/tasks/${taskId}`);
        if (!active) return;
        setState({ taskId, task: next });
        if (["pending", "running"].includes(next.status)) window.setTimeout(poll, 1600);
      } catch (error) {
        if (active) setState({ taskId, task: { task_id: taskId, project_id: "", task_type: "", status: "failed", progress: 0, message: error instanceof Error ? error.message : "Could not load task", result_id: null, error: "Task status unavailable", created_at: "", updated_at: "" } });
      }
    };
    void poll();
    return () => { active = false; };
  }, [taskId]);
  return state?.taskId === taskId ? state.task : null;
}

