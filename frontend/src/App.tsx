import { useEffect, useState } from "react";
import { fetchHealth, fetchSttStatus, fetchTtsStatus, type Health, type SttStatus, type TtsStatus } from "./api";
import VoicePanel from "./VoicePanel";

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [stt, setStt] = useState<SttStatus | null>(null);
  const [tts, setTts] = useState<TtsStatus | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const load = () => {
      fetchHealth()
        .then((h) => {
          setHealth(h);
          setError(null);
        })
        .catch((e: Error) => setError(e.message));
      fetchSttStatus()
        .then(setStt)
        .catch(() => setStt(null));
      fetchTtsStatus()
        .then(setTts)
        .catch(() => setTts(null));
    };
    load();
    const id = setInterval(load, 5000);
    return () => clearInterval(id);
  }, []);

  const status = error ? "error" : (health?.status ?? "connecting");

  const ollamaText = !health
    ? ""
    : !health.ollama.ok
      ? "not reachable"
      : health.ollama.model_available === false
        ? `model ${health.ollama.model} not installed`
        : `ok – ${health.ollama.model ?? "model"}`;

  const sttText = !stt
    ? ""
    : !stt.installed
      ? "not installed"
      : `${stt.model} (${stt.device}, ${stt.compute_type})${stt.loaded ? "" : stt.model_downloaded ? " – ready" : " – downloads on first use"}`;

  const ttsText = !tts
    ? ""
    : !tts.enabled
      ? "off (text only)"
      : !tts.installed
        ? "not installed"
        : `${tts.voice}${tts.loaded ? "" : tts.voice_downloaded ? " – ready" : " – downloads on first use"}`;

  return (
    <main className="app">
      <h1>JARVIS</h1>
      <p className="tagline">Phase 4 – voice output</p>

      <section className="card">
        <div className="row">
          <span>Backend</span>
          <span className={`badge ${status}`}>{error ? "unreachable" : status}</span>
        </div>
        {error && <p className="muted">Cannot reach the backend: {error}</p>}
        {health && (
          <>
            <div className="row">
              <span>Version</span>
              <span>{health.version}</span>
            </div>
            <div className="row">
              <span>Database</span>
              <span>{health.database.ok ? `ok (schema v${health.database.schema_version})` : "error"}</span>
            </div>
            <div className="row">
              <span>Ollama</span>
              <span>{ollamaText}</span>
            </div>
            {stt && (
              <div className="row">
                <span>Speech</span>
                <span>{sttText}</span>
              </div>
            )}
            {tts && (
              <div className="row">
                <span>Voice</span>
                <span>{ttsText}</span>
              </div>
            )}
          </>
        )}
      </section>

      <VoicePanel />
    </main>
  );
}
