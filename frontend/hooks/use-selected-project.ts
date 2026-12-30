"use client";
import { useEffect, useState } from "react";
import { api } from "@/services/api";
import type { Project, PageResult } from "@/types";

export function useSelectedProject() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    api<PageResult<Project>>("/projects?limit=100").then((result) => {
      if (!active) return;
      setProjects(result.items);
      const queryProject = typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("project") : null;
      const stored = typeof window !== "undefined" ? localStorage.getItem("selectedProjectId") : null;
      const selected = result.items.find((item) => item.id === queryProject) || result.items.find((item) => item.id === stored) || result.items[0];
      if (selected) { setProjectId(selected.id); localStorage.setItem("selectedProjectId", selected.id); }
    }).catch((reason: Error) => active && setError(reason.message)).finally(() => active && setLoading(false));
    return () => { active = false; };
  }, []);
  const select = (id: string) => { setProjectId(id); localStorage.setItem("selectedProjectId", id); };
  const project = projects.find((item) => item.id === projectId);
  return { projects, projectId, project, select, loading, error };
}

