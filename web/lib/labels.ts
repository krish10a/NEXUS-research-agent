/** Plain-English labels for all internal NEXUS enums (zero raw SNAKE_CASE in UI). */

export const TRUST_LABELS: Record<string, string> = {
  OBSERVED_FACT: "Direct Fact",
  REPRODUCED_EMPIRICALLY: "Tested & Verified",
  INDEPENDENTLY_CORROBORATED: "Confirmed (2+ Sources)",
  DISPUTED: "Conflicting Reports",
  SOURCE_ATTRIBUTED: "Single Source",
  MODEL_INFERENCE: "AI Summary",
  FORECAST: "Prediction",
  UNVERIFIED: "Needs Review",
  SUPERSEDED: "Updated (Older Version)",
  SUPPORTED: "Supported",
  CORROBORATED: "Confirmed",
  CONTESTED: "Conflicting Reports",
  REFUTED: "Disproved",
};

export const VIDEO_LABELS: Record<string, string> = {
  AUDIO_VISUAL_SAMPLED: "Watched Video (Audio + Slides)",
  FULL_MULTIMODAL: "Watched Video (Audio + Slides)",
  SAMPLED_FRAMES: "Watched Video (Audio + Slides)",
  AUDIO_PLUS_KEYFRAMES: "Watched Video (Audio + Slides)",
  TRANSCRIPT_ONLY: "Read Captions Only",
  METADATA_ONLY: "Title & Info Only",
  UNAVAILABLE: "Video Unavailable",
};

export const STATUS_LABELS: Record<string, string> = {
  QUEUED: "In Queue",
  PENDING: "In Queue",
  READY: "In Queue",
  BLOCKED: "Waiting",
  PLANNING: "Planning",
  RUNNING: "Working...",
  WAITING: "Waiting",
  WAITING_QUOTA: "Paused (Limit Reset)",
  RETRY_SCHEDULED: "Retrying Soon",
  COMPLETED: "Done",
  PARTIAL: "Done (Partial)",
  FAILED: "Failed",
  DEAD_LETTER: "Failed",
  CANCELLED: "Stopped",
};

export const CHANNEL_LABELS: Record<string, string> = {
  attention_score: "Online Buzz",
  research_score: "Research Papers",
  dev_adoption_score: "Developer Activity",
  prod_adoption_score: "Real-World Use",
};

export function labelTrust(value: string | null | undefined): string {
  if (!value) return "Single Source";
  return TRUST_LABELS[value] ?? "Single Source";
}

export const SOURCE_TYPE_LABELS: Record<string, string> = {
  ARXIV: "Paper",
  ARXIV_CAT: "arXiv",
  RSS: "Blog",
  RSS_FEED: "Blog",
  GITHUB: "Repo",
  GITHUB_REPO: "GitHub",
  YOUTUBE: "Video",
  YT_CHANNEL: "YouTube",
  OPENALEX: "Paper",
  PDF: "Paper",
  NEWS: "News",
  WEB: "Web",
  MANUAL: "Note",
};

export function labelSourceType(value: string | null | undefined): string {
  if (!value) return "Web";
  return SOURCE_TYPE_LABELS[value] ?? "Web";
}

export function labelVideo(value: string | null | undefined): string {
  if (!value) return "Article";
  return VIDEO_LABELS[value] ?? "Article";
}

export const MODEL_LABELS: Record<string, string> = {
  "groq:qwen": "Groq · Qwen 3.8 (27B)",
  "groq:guard": "Groq · Prompt Shield",
  "nim:nemotron_ultra": "NVIDIA · Nemotron Ultra",
  "nim:glm_flash": "NVIDIA · GLM 5.3 Flash",
  "nim:inkling_small": "NVIDIA · Inkling 2 Small",
  "gemini:flash": "Google · Gemini Flash",
  "gemini:lite": "Google · Gemini Flash-Lite",
  "local:ollama": "Local · Ollama",
};

export function labelModelName(key: string): string {
  return MODEL_LABELS[key] ?? key;
}

export function labelStatus(value: string | null | undefined): string {
  if (!value) return "Waiting";
  return STATUS_LABELS[value] ?? "Working...";
}
