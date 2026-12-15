import type { MatchParticipant } from "./api";

const QUEUE_NAMES: Record<number, string> = {
  400: "Normal Draft",
  420: "Ranked Solo/Duo",
  430: "Normal Blind",
  440: "Ranked Flex",
  450: "ARAM",
  480: "Swiftplay",
  490: "Quickplay",
  700: "Clash",
  720: "ARAM Clash",
  830: "Co-op vs AI",
  840: "Co-op vs AI",
  850: "Co-op vs AI",
  870: "Co-op vs AI",
  880: "Co-op vs AI",
  890: "Co-op vs AI",
  900: "ARURF",
  1020: "One for All",
  1300: "Nexus Blitz",
  1400: "Ultimate Spellbook",
  1700: "Arena",
  1900: "URF",
};

export function formatDate(timestamp: number): string {
  return new Date(timestamp).toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

export function formatDateTime(isoOrTimestamp: string | number): string {
  const date = new Date(isoOrTimestamp);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatDuration(seconds: number): string {
  return `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, "0")}s`;
}

export function queueName(queueId: number, gameMode: string): string {
  return QUEUE_NAMES[queueId] ?? gameMode.replace(/_/g, " ");
}

export function kda(participant: MatchParticipant): string {
  return `${participant.kills} / ${participant.deaths} / ${participant.assists}`;
}

export function killParticipation(participant: MatchParticipant): string {
  const value = participant.kill_participation ?? 0;
  return `${Math.round(value * 100)}% KP`;
}

export function winRatePercent(wins: number, games: number): number | null {
  if (games <= 0) return null;
  return Math.round((wins / games) * 100);
}
