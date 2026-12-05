import { useCallback, useEffect, useState } from "react";
import { localAgentBase } from "./localAgentFetch";

const AGENT = localAgentBase(import.meta.env.VITE_NEXORA_LOCAL_AGENT);
type Profile = { machine?: Record<string, unknown>; gpu?: Record<string, unknown>; readiness?: number | null; [key: string]: unknown };
type DeviceBond = { enabled: boolean; limits?: { cpu_percent?: number; ram_percent?: number; gpu_percent?: number } };

export default function PCConnectionCard({ onConnected }: { onConnected?: () => void }) {
  const [token, setToken] = useState(() => sessionStorage.getItem("nexora:local-agent-token") ?? "");
  const [agent, setAgent] = useState<"checking" | "running" | "offline">("checking");
  const [profile, setProfile] = useState<Profile | null>(null);
  const [bond, setBond] = useState<DeviceBond | null>(null);
  const [state, setState] = useState<"not-connected" | "connected" | "permission">("not-connected");
  const [message, setMessage] = useState("Checking whether the NEXORA Local Agent is running on this PC…");
  const [busy, setBusy] = useState(false);

  const checkHealth = useCallback(async () => {
    try {
      const response = await fetch(AGENT + "/health", { signal: AbortSignal.timeout(2500) });
      if (!response.ok) throw new Error("Agent health check failed");
      setAgent("running");
      setMessage(current => current.startsWith("PC connected") || current.startsWith("Your PC session expired") ? current : "Computer detected. Pair once to authorize this NEXORA account; hardware discovery happens automatically.");
    } catch {
      setAgent("offline");
      setState("not-connected");
      setProfile(null);
      setMessage("Local Agent not detected. Install and start the NEXORA PC app, then retry. Browser recovery copies remain available.");
    }
  }, []);

  useEffect(() => {
    void checkHealth();
    const poll = window.setInterval(() => { void checkHealth(); }, 8000);
    const onExpired = () => {
      sessionStorage.removeItem("nexora:local-agent-token");
      setState("permission");
      setProfile(null);
      setMessage("Your PC session expired. Pair this browser again; unsynced edits remain in the browser recovery copy.");
    };
    window.addEventListener("nexora:local-agent-session-expired", onExpired);
    return () => { window.clearInterval(poll); window.removeEventListener("nexora:local-agent-session-expired", onExpired); };
  }, [checkHealth]);

  async function connect() {
    let permissionDenied = false;
    setBusy(true);
    try {
      const response = await fetch(AGENT + "/system/capabilities", {
        headers: { Authorization: "Bearer " + token.trim() },
        signal: AbortSignal.timeout(8000)
      });
      const body = await response.json().catch(() => ({}));
      if (response.status === 401) {
        permissionDenied = true;
        setState("permission");
        throw new Error(body.detail ?? "Pairing token expired or is invalid. Pair this browser again.");
      }
      if (!response.ok) throw new Error(body.detail ?? "Could not read PC capabilities.");
      const readinessResponse = await fetch(AGENT + "/requirements/check", {
        method: "POST",
        headers: { Authorization: "Bearer " + token.trim(), "Content-Type": "application/json" },
        body: JSON.stringify({ profile: "movie_processing" }),
        signal: AbortSignal.timeout(8000)
      });
      const readinessBody = await readinessResponse.json().catch(() => ({}));
      if (!readinessResponse.ok) throw new Error(readinessBody.detail ?? "Could not evaluate local video-processing requirements.");
      const bondResponse = await fetch(AGENT + "/device-access-bond", { headers: { Authorization: "Bearer " + token.trim() }, signal: AbortSignal.timeout(8000) });
      const bondBody = await bondResponse.json().catch(() => ({}));
      if (!bondResponse.ok) throw new Error(bondBody.detail ?? "Could not read device-access permissions.");
      setBond(bondBody as DeviceBond);
      const checks = Array.isArray(readinessBody.checks) ? readinessBody.checks : [];
      const passCount = checks.filter((item: { status?: string }) => item.status === "pass").length;
      setProfile({ ...(body as Profile), readiness: checks.length ? Math.round(passCount / checks.length * 100) : null });
      setState(bondBody.enabled ? "connected" : "permission");
      sessionStorage.setItem("nexora:local-agent-token", token.trim());
      window.dispatchEvent(new Event("nexora:local-agent-connected"));
      setMessage(bondBody.enabled ? (readinessBody.summary ?? "PC connected for this browser session.") : "PC connected, but device resource access is not enabled. Review CPU, RAM and GPU permission in the PC app.");
      onConnected?.();
    } catch (error) {
      if (!permissionDenied) setState("not-connected");
      setMessage(error instanceof Error ? error.message : "PC connection failed. Retry.");
    } finally { setBusy(false); }
  }

  const readiness = typeof profile?.readiness === "number" ? Math.max(0, Math.min(100, profile.readiness)) : null;
  return <section className="pc-connect-card" data-tour="connect-pc" aria-labelledby="pc-connect-title">
    <div className="pc-connect-copy">
      <small>YOUR COMPUTER · LOCAL PROCESSING</small>
      <h3 id="pc-connect-title">Computer connection</h3>
      <p>NEXORA automatically detects your CPU, memory, storage and supported GPU. Your computer performs video analysis, 3D generation and game builds; project files stay local.</p>
      <div className="pc-connect-status" role="status"><span className={"pc-led " + (state === "connected" ? "online" : state === "permission" ? "warning" : "")}/>{state === "connected" ? "Connected" : state === "permission" ? "Permission needed" : agent === "offline" ? "Not connected · PC app not detected" : "Not connected"}</div>
      <label className="pc-token-label">One-time pairing token
        <input type="password" value={token} onChange={event => setToken(event.target.value)} placeholder="Enter the pairing token" autoComplete="off"/>
      </label>
      <small className="pc-connect-hint">You do not choose a CPU or GPU. NEXORA reads available hardware and selects a safe local workload automatically.</small>
      <div className="pc-connect-actions">
        <button className="button primary" onClick={() => void connect()} disabled={busy || agent !== "running" || !token.trim()}>{busy ? "Connecting…" : "Connect PC"}</button>
        <button className="button secondary" onClick={() => void checkHealth()}>Retry detection</button>
      </div>
      <p className="pc-connect-message" aria-live="polite">{message}</p>
    </div>
    <div className="pc-readiness">
      <b>Device readiness</b>
      <strong>{readiness === null ? "Awaiting connection" : readiness + "%"}</strong>
      <div className="pc-readiness-track"><span style={{ width: (readiness ?? 0) + "%" }}/></div>
      <small>{profile ? "Score is the percentage of local video-workload checks passing; it is not a benchmark." : "Hardware is detected automatically after the one-time account pairing."}</small>
      {bond && <div className="pc-bond-details"><b>Device Access · {bond.enabled ? "Enabled" : "Permission needed"}</b><span>CPU {bond.limits?.cpu_percent ?? 70}% · RAM {bond.limits?.ram_percent ?? 70}% · GPU {bond.limits?.gpu_percent ?? 70}%</span><small>These ceilings apply only while a creator-started job is running.</small></div>}
      {agent === "offline" && import.meta.env.VITE_NEXORA_PC_DOWNLOAD_URL && <a href={import.meta.env.VITE_NEXORA_PC_DOWNLOAD_URL} target="_blank" rel="noreferrer">Download NEXORA PC app</a>}
    </div>
  </section>;
}
