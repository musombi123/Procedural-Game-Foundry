import { useCallback, useEffect, useRef, useState } from "react";
import { localAgentBase } from "./localAgentFetch";
import "./PublishingCenter.css";

const ENGINE = localAgentBase(import.meta.env.VITE_NEXORA_LOCAL_AGENT) + "/engine";
type SigningStatus = { configured: boolean; keystore_filename?: string | null; key_alias?: string; credential_storage?: string; password_exposed?: boolean };
type Artifact = { id: string; filename: string; path: string; content_type?: string; artifact_format?: string; build_type?: string; download_url?: string };
type Job = { id: string; state: string; progress: number; message: string; error?: string | null; artifacts?: Artifact[] };
type ReleaseManifest = { prepared: boolean; manifest: Record<string, unknown>; manifest_path: string };

async function parseResponse<T>(response: Response): Promise<T> {
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body?.detail;
    throw new Error(typeof detail === "string" ? detail : detail?.message || "Local NEXORA request failed (" + response.status + ").");
  }
  return body as T;
}

export default function PublishingCenter({ projectId, projectName }: { projectId: string; projectName: string }) {
  const token = sessionStorage.getItem("nexora:local-agent-token") ?? "";
  const fileRef = useRef<HTMLInputElement>(null);
  const [target, setTarget] = useState<"web" | "android" | "windows">("android");
  const [artifactFormat, setArtifactFormat] = useState<"apk" | "aab">("apk");
  const [buildType, setBuildType] = useState<"debug" | "release">("debug");
  const [appName, setAppName] = useState(projectName);
  const [packageId, setPackageId] = useState("com.studio.mygame");
  const [versionName, setVersionName] = useState("1.0.0");
  const [versionCode, setVersionCode] = useState("1");
  const [signing, setSigning] = useState<SigningStatus | null>(null);
  const [keyAlias, setKeyAlias] = useState("");
  const [keystorePassword, setKeystorePassword] = useState("");
  const [confirmVault, setConfirmVault] = useState(false);
  const [savingSigning, setSavingSigning] = useState(false);
  const [building, setBuilding] = useState(false);
  const [job, setJob] = useState<Job | null>(null);
  const [manifest, setManifest] = useState<ReleaseManifest | null>(null);
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);

  const headers = useCallback((json = true) => ({
    Authorization: "Bearer " + token,
    ...(json ? { "Content-Type": "application/json" } : {}),
    Accept: "application/json",
  }), [token]);

  const refreshSigning = useCallback(async () => {
    if (!token) return;
    const response = await fetch(ENGINE + "/api/v1/desktop/projects/" + encodeURIComponent(projectId) + "/publishing/android-signing", { headers: headers() });
    const data = await parseResponse<SigningStatus>(response);
    setSigning(data);
  }, [headers, projectId, token]);

  useEffect(() => {
    setAppName(projectName);
    setJob(null);
    setManifest(null);
    setMessage("");
    if (!token) {
      setSigning(null);
      setMessage("Connect your computer from Overview before configuring and exporting this game.");
      return;
    }
    setLoading(true);
    void refreshSigning().catch((error) => setMessage(error instanceof Error ? error.message : "Could not inspect local signing setup."))
      .finally(() => setLoading(false));
  }, [projectId, projectName, refreshSigning, token]);

  async function saveSigning() {
    const file = fileRef.current?.files?.[0];
    if (!file) { setMessage("Choose your existing .jks or .keystore file first."); return; }
    if (!keyAlias.trim() || !keystorePassword) { setMessage("Enter the keystore alias and password."); return; }
    if (!confirmVault) { setMessage("Confirm secure local storage before saving the signing setup."); return; }
    setSavingSigning(true);
    setMessage("");
    try {
      const form = new FormData();
      form.append("keystore", file);
      form.append("key_alias", keyAlias.trim());
      form.append("keystore_password", keystorePassword);
      form.append("confirm_secure_storage", "true");
      const response = await fetch(ENGINE + "/api/v1/desktop/projects/" + encodeURIComponent(projectId) + "/publishing/android-signing/upload", {
        method: "POST", headers: { Authorization: "Bearer " + token, Accept: "application/json" }, body: form,
      });
      const result = await parseResponse<SigningStatus & { password_saved: boolean }>(response);
      setSigning({ configured: result.configured, keystore_filename: result.keystore_filename, key_alias: result.key_alias, credential_storage: result.credential_storage, password_exposed: false });
      setKeystorePassword("");
      if (fileRef.current) fileRef.current.value = "";
      setConfirmVault(false);
      setMessage("Android release signing validated and saved on this computer. The password is not stored in the project or sent to the cloud.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Signing setup could not be saved.");
    } finally { setSavingSigning(false); }
  }

  async function removeSigning() {
    if (!window.confirm("Remove this project's saved Android signing configuration and local keystore copy?")) return;
    setSavingSigning(true);
    try {
      const response = await fetch(ENGINE + "/api/v1/desktop/projects/" + encodeURIComponent(projectId) + "/publishing/android-signing", { method: "DELETE", headers: headers(false) });
      await parseResponse(response);
      setSigning({ configured: false });
      setMessage("Android signing configuration and local keystore copy removed.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not remove signing details.");
    } finally { setSavingSigning(false); }
  }

  async function createExport() {
    if (!token) { setMessage("Connect your Local Agent first."); return; }
    if (target === "android" && buildType === "release" && !signing?.configured) {
      setMessage("Release APK/AAB requires a validated Android signing keystore. Configure it below before building.");
      return;
    }
    if (target === "android" && !/^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$/.test(packageId.trim())) {
      setMessage("Enter a valid reverse-DNS Android package ID, for example com.studio.mygame.");
      return;
    }
    setBuilding(true);
    setManifest(null);
    setMessage("Checking your export balance and preparing the local build…");
    try {
      const response = await fetch(ENGINE + "/api/v1/workspace/projects/" + encodeURIComponent(projectId) + "/jobs", {
        method: "POST", headers: headers(),
        body: JSON.stringify({
          kind: "build.export", target,
          android: target === "android" ? {
            package_id: packageId.trim().toLowerCase(), app_name: appName.trim(),
            version_name: versionName.trim(), version_code: Math.max(1, Number.parseInt(versionCode, 10) || 1),
            artifact_format: artifactFormat, build_type: buildType,
          } : {},
        }),
      });
      const created = await parseResponse<Job>(response);
      setJob(created);
      setMessage("Export job accepted on your computer. One export credit is reserved and consumed only if the build succeeds.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Export could not be started.");
    } finally { setBuilding(false); }
  }

  const refreshJob = useCallback(async () => {
    if (!job?.id || !token) return;
    try {
      const response = await fetch(ENGINE + "/api/v1/workspace/projects/" + encodeURIComponent(projectId) + "/jobs", { headers: headers(false) });
      const data = await parseResponse<{ jobs: Job[] }>(response);
      const found = data.jobs.find((item) => item.id === job.id);
      if (found) {
        setJob(found);
        const state = found.state.toLowerCase();
        if (state === "completed") setMessage("Export completed. Your export credit has been consumed and your artifact is ready.");
        if (state === "failed") setMessage("The export failed. NEXORA has released the reserved export credit where the control plane is reachable.");
      }
    } catch { /* A temporary poll failure does not cancel the local build. */ }
  }, [headers, job?.id, projectId, token]);

  useEffect(() => {
    if (!job?.id || ["completed", "failed", "cancelled", "interrupted"].includes(job.state.toLowerCase())) return;
    const timer = window.setInterval(() => { void refreshJob(); }, 2500);
    return () => window.clearInterval(timer);
  }, [job?.id, job?.state, refreshJob]);

  async function prepareHandoff(artifact: Artifact) {
    setLoading(true);
    setMessage("Preparing a local release manifest. This does not submit the game to a store.");
    try {
      const response = await fetch(ENGINE + "/api/v1/desktop/projects/" + encodeURIComponent(projectId) + "/publish/prepare", {
        method: "POST", headers: headers(),
        body: JSON.stringify({ platform: target, artifact_id: artifact.id }),
      });
      setManifest(await parseResponse<ReleaseManifest>(response));
      setMessage("Release handoff prepared locally. Review your store account, legal agreements and platform requirements before submitting.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Release handoff could not be prepared.");
    } finally { setLoading(false); }
  }

  async function downloadArtifact(artifact: Artifact) {
    setLoading(true);
    try {
      const response = await fetch(ENGINE + (artifact.download_url || ""), { headers: headers(false) });
      if (!response.ok) throw new Error("Artifact download failed (" + response.status + ").");
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = artifact.filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not download the export artifact.");
    } finally { setLoading(false); }
  }

  const releaseAndroid = target === "android" && buildType === "release";
  const completedArtifacts = job?.state.toLowerCase() === "completed" ? job.artifacts ?? [] : [];

  return <section className="publishing-shell">
    <header className="publishing-hero">
      <div><small>NEXORA · LOCAL RELEASE FACTORY</small><h2>Build and package your game.</h2><p>{projectName} stays in your workspace. Exports run on your connected computer; the account service only authorizes the export credit.</p></div>
      <div className="publishing-execution"><span className="publishing-led"/><b>Creator-device builds</b><small>No cloud build minutes</small></div>
    </header>
    {!token && <div className="publishing-warning">Your computer is not connected in this session. Open Overview and approve the Local Agent connection first.</div>}
    {message && <div className="publishing-message" role="status">{message}</div>}

    <section className="publishing-panel">
      <div className="publishing-panel-heading"><div><small>01 · CHOOSE A TARGET</small><h3>Export configuration</h3><p>Each completed platform export consumes one export credit by default. Editing and local previews do not.</p></div></div>
      <div className="publishing-targets">
        {(["web", "android", "windows"] as const).map((item) => <button key={item} className={target === item ? "publishing-target active" : "publishing-target"} onClick={() => setTarget(item)}><strong>{item === "web" ? "WEB" : item === "android" ? "ANDROID" : "WINDOWS"}</strong><span>{item === "web" ? "Browser game" : item === "android" ? "APK / AAB" : "Desktop executable"}</span></button>)}
      </div>
      {target === "android" && <div className="publishing-form-grid">
        <label>Build format<select value={artifactFormat} onChange={(event) => setArtifactFormat(event.target.value as "apk" | "aab")}><option value="apk">Android APK</option><option value="aab">Android App Bundle (AAB)</option></select></label>
        <label>Build type<select value={buildType} onChange={(event) => setBuildType(event.target.value as "debug" | "release")}><option value="debug">Debug · device testing</option><option value="release">Release · signed distribution</option></select></label>
        <label>Game display name<input value={appName} onChange={(event) => setAppName(event.target.value)} maxLength={48}/></label>
        <label>Application / package ID<input value={packageId} onChange={(event) => setPackageId(event.target.value)} placeholder="com.studio.mygame"/></label>
        <label>Version name<input value={versionName} onChange={(event) => setVersionName(event.target.value)} maxLength={32}/></label>
        <label>Version code<input type="number" min="1" max="2100000000" value={versionCode} onChange={(event) => setVersionCode(event.target.value)}/></label>
      </div>}
      {releaseAndroid && <div className="publishing-release-note"><b>Release signing required.</b> A release APK or AAB must use a keystore and alias you control. Debug APKs are for testing and are not suitable for Google Play release submission.</div>}
      <button className="publishing-build" disabled={!token || building || loading} onClick={() => void createExport()}>{building ? "Submitting…" : "Build " + (target === "web" ? "Web game" : target === "android" ? artifactFormat.toUpperCase() : "Windows game") + " →"}</button>
    </section>

    {releaseAndroid && <section className="publishing-panel">
      <div className="publishing-panel-heading"><div><small>02 · ANDROID SIGNING</small><h3>Release credentials</h3><p>Choose your keystore file and enter its alias and password. The keystore stays on your computer; the password is saved in its secure credential vault.</p></div><span className={signing?.configured ? "publishing-status good" : "publishing-status"}>{signing?.configured ? "Validated" : "Not configured"}</span></div>
      {signing?.configured && <div className="publishing-saved"><b>Signing is configured</b><span>Alias: {signing.key_alias} · File: {signing.keystore_filename} · Password: hidden in OS credential vault</span><button className="publishing-remove" disabled={savingSigning} onClick={() => void removeSigning()}>Remove credentials</button></div>}
      <div className="publishing-form-grid">
        <label>Android keystore file<input ref={fileRef} type="file" accept=".jks,.keystore,application/octet-stream"/></label>
        <label>Key alias<input value={keyAlias} onChange={(event) => setKeyAlias(event.target.value)} autoComplete="off" placeholder="Your signing alias"/></label>
        <label className="publishing-wide">Keystore password<input type="password" value={keystorePassword} onChange={(event) => setKeystorePassword(event.target.value)} autoComplete="new-password" placeholder="Used only for local validation and vault storage"/></label>
      </div>
      <label className="publishing-consent"><input type="checkbox" checked={confirmVault} onChange={(event) => setConfirmVault(event.target.checked)}/><span>I authorize NEXORA Desktop to keep this keystore on this computer and store its password in the operating-system credential vault. The password is not uploaded to the Nexora cloud.</span></label>
      <button className="publishing-secondary" disabled={!token || savingSigning} onClick={() => void saveSigning()}>{savingSigning ? "Validating and saving…" : signing?.configured ? "Replace and validate signing credentials" : "Validate and save release signing"}</button>
    </section>}

    {job && <section className="publishing-panel">
      <div className="publishing-panel-heading"><div><small>03 · LOCAL BUILD</small><h3>Export job</h3><p>{job.message}</p></div><span className="publishing-status">{job.state.toUpperCase()}</span></div>
      <div className="publishing-progress"><span style={{ width: Math.max(0, Math.min(100, job.progress || 0)) + "%" }}/></div>
      <div className="publishing-progress-caption"><span>{job.progress || 0}%</span><span>Job {job.id.slice(0, 12)}</span></div>
      {job.error && <pre className="publishing-error">{job.error}</pre>}
      {completedArtifacts.map((artifact) => <div className="publishing-artifact" key={artifact.id}><span><b>{artifact.filename}</b><small>{artifact.content_type || artifact.artifact_format || "Build artifact"}</small></span><button className="publishing-secondary" disabled={loading} onClick={() => void downloadArtifact(artifact)}>Download</button><button className="publishing-secondary" disabled={loading} onClick={() => void prepareHandoff(artifact)}>Prepare release manifest</button></div>)}
    </section>}

    {manifest && <section className="publishing-panel"><div className="publishing-panel-heading"><div><small>04 · STORE HANDOFF</small><h3>Release manifest prepared</h3><p>Local release metadata and artifact checksum have been written into this project's releases folder.</p></div></div><pre className="publishing-manifest">{JSON.stringify(manifest.manifest, null, 2)}</pre><small>Submitting to app stores is a separate creator-controlled step. Nexora has not uploaded or published this game.</small></section>}
  </section>;
}
