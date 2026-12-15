export function makeElement<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className: string,
  text?: string,
): HTMLElementTagNameMap[K] {
  const element = document.createElement(tag);
  element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

export function makeButton(className: string, text: string, action: () => void): HTMLButtonElement {
  const button = makeElement("button", className, text);
  button.type = "button";
  button.addEventListener("click", action);
  return button;
}

export function buildEmptyState(title: string, message: string, error = false): HTMLElement {
  const empty = makeElement("div", `empty-state${error ? " is-error" : ""}`);
  empty.append(
    makeElement("span", error ? "empty-mark error-mark" : "empty-mark", error ? "!" : "✦"),
    makeElement("h3", "", title),
    makeElement("p", "", message),
  );
  return empty;
}

export function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}
