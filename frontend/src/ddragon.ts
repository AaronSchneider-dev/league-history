const FALLBACK_DDRAGON_VERSION = "15.1.1";

const CHAMPION_KEY_FIXES: Record<string, string> = {
  FiddleSticks: "Fiddlesticks",
};

const SUMMONER_SPELLS: Record<number, { key: string; label: string }> = {
  1: { key: "SummonerBoost", label: "Cleanse" },
  3: { key: "SummonerExhaust", label: "Exhaust" },
  4: { key: "SummonerFlash", label: "Flash" },
  6: { key: "SummonerHaste", label: "Ghost" },
  7: { key: "SummonerHeal", label: "Heal" },
  11: { key: "SummonerSmite", label: "Smite" },
  12: { key: "SummonerTeleport", label: "Teleport" },
  13: { key: "SummonerMana", label: "Clarity" },
  14: { key: "SummonerDot", label: "Ignite" },
  21: { key: "SummonerBarrier", label: "Barrier" },
  30: { key: "SummonerPoroRecall", label: "To the King!" },
  31: { key: "SummonerPoroThrow", label: "Poro Toss" },
  32: { key: "SummonerSnowball", label: "Mark" },
  39: { key: "SummonerSnowURFSnowball_Mark", label: "Mark" },
  54: { key: "Summoner_UltBookPlaceholder", label: "Placeholder" },
  55: { key: "Summoner_UltBookSmitePlaceholder", label: "Attack-Smite" },
  2201: { key: "SummonerCherryHold", label: "Flee" },
  2202: { key: "SummonerCherryFlash", label: "Flash" },
};

let latestVersionPromise: Promise<string> | null = null;
const runeIconsByPatch = new Map<string, Promise<Map<number, string>>>();

function getLatestVersion(): Promise<string> {
  if (!latestVersionPromise) {
    latestVersionPromise = fetch("https://ddragon.leagueoflegends.com/api/versions.json")
      .then(async (response) => {
        if (!response.ok) return FALLBACK_DDRAGON_VERSION;
        const versions = (await response.json()) as unknown;
        if (Array.isArray(versions) && typeof versions[0] === "string" && versions[0]) {
          return versions[0];
        }
        return FALLBACK_DDRAGON_VERSION;
      })
      .catch(() => FALLBACK_DDRAGON_VERSION);
  }
  return latestVersionPromise;
}

export function patchFor(gameVersion: string): string | null {
  const parts = gameVersion.trim().split(".");
  if (parts.length >= 2 && /^\d+$/.test(parts[0]) && /^\d+$/.test(parts[1])) {
    return `${parts[0]}.${parts[1]}.1`;
  }
  return null;
}

async function resolvePatch(gameVersion: string): Promise<string> {
  return patchFor(gameVersion) ?? (await getLatestVersion());
}

function normalizeChampionKey(championName: string): string {
  const fixed = CHAMPION_KEY_FIXES[championName];
  if (fixed) return fixed;
  return championName.replace(/['.\s]/g, "");
}

function setVersionedImage(
  image: HTMLImageElement,
  gameVersion: string,
  buildPath: (patch: string) => string,
): void {
  const directPatch = patchFor(gameVersion);
  const attachErrorHandler = (triedLatest: boolean): void => {
    image.addEventListener(
      "error",
      () => {
        if (triedLatest) {
          image.classList.add("asset-missing");
          return;
        }
        void getLatestVersion().then((latest) => {
          if (latest === directPatch) {
            image.classList.add("asset-missing");
            return;
          }
          attachErrorHandler(true);
          image.src = `https://ddragon.leagueoflegends.com/cdn/${latest}/${buildPath(latest)}`;
        });
      },
      { once: true },
    );
  };

  if (directPatch) {
    attachErrorHandler(false);
    image.src = `https://ddragon.leagueoflegends.com/cdn/${directPatch}/${buildPath(directPatch)}`;
  } else {
    void getLatestVersion().then((latest) => {
      attachErrorHandler(true);
      image.src = `https://ddragon.leagueoflegends.com/cdn/${latest}/${buildPath(latest)}`;
    });
  }
}

function getRuneIcons(version: string): Promise<Map<number, string>> {
  const key = patchFor(version) ?? "__latest__";
  const cached = runeIconsByPatch.get(key);
  if (cached) return cached;

  const icons = resolvePatch(version)
    .then((patch) =>
      fetch(`https://ddragon.leagueoflegends.com/cdn/${patch}/data/en_US/runesReforged.json`),
    )
    .then(async (response) => {
      if (!response.ok) return new Map<number, string>();
      const styles = (await response.json()) as Array<{
        id: number;
        icon: string;
        slots?: Array<{ runes?: Array<{ id: number; icon: string }> }>;
      }>;
      const map = new Map<number, string>();
      for (const style of styles) {
        map.set(style.id, style.icon);
        for (const slot of style.slots ?? []) {
          for (const rune of slot.runes ?? []) map.set(rune.id, rune.icon);
        }
      }
      return map;
    })
    .catch(() => new Map<number, string>());

  runeIconsByPatch.set(key, icons);
  return icons;
}

export function appendChampionIcon(
  container: HTMLElement,
  championName: string,
  version: string,
): void {
  const image = document.createElement("img");
  image.className = "champion-icon";
  image.alt = `${championName} portrait`;
  image.loading = "lazy";
  const championKey = encodeURIComponent(normalizeChampionKey(championName));
  setVersionedImage(image, version, () => `img/champion/${championKey}.png`);
  container.append(image);
}

export function appendItemIcons(container: HTMLElement, items: number[], version: string): void {
  const itemRow = document.createElement("span");
  itemRow.className = "item-icons";
  for (const itemId of items) {
    if (!itemId) continue;
    const image = document.createElement("img");
    image.alt = `Item ${itemId}`;
    image.title = `Item ${itemId}`;
    image.loading = "lazy";
    setVersionedImage(image, version, () => `img/item/${itemId}.png`);
    itemRow.append(image);
  }
  container.append(itemRow);
}

export function appendSpellIcons(
  container: HTMLElement,
  spellIds: number[],
  version: string,
): void {
  const spells = document.createElement("span");
  spells.className = "item-icons";
  for (const spellId of spellIds) {
    const spell = SUMMONER_SPELLS[spellId];
    if (!spell) continue;
    const image = document.createElement("img");
    image.alt = spell.label;
    image.title = spell.label;
    image.loading = "lazy";
    setVersionedImage(image, version, () => `img/spell/${spell.key}.png`);
    spells.append(image);
  }
  container.append(spells);
}

export function appendRuneIcons(container: HTMLElement, runeIds: number[], version: string): void {
  const runeRow = document.createElement("span");
  runeRow.className = "item-icons";
  for (const runeId of runeIds) {
    const image = document.createElement("img");
    image.alt = `Rune ${runeId}`;
    image.title = `Rune ${runeId}`;
    image.loading = "lazy";
    image.addEventListener("error", () => image.classList.add("asset-missing"), { once: true });
    void getRuneIcons(version).then((icons) => {
      const icon = icons.get(runeId);
      // Data Dragon serves Runes Reforged images under the versionless /cdn/img/ root.
      if (icon) image.src = `https://ddragon.leagueoflegends.com/cdn/img/${icon}`;
      else image.classList.add("asset-missing");
    });
    runeRow.append(image);
  }
  container.append(runeRow);
}
