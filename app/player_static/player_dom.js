export const $ = id => document.getElementById(id);

export function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

export function closingPrompt(turn) {
  return turn.closing_prompt || (turn.turn_index > 0 ? "你接下来怎么做？" : "");
}
