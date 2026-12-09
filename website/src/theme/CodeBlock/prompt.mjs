const PROMPT_LANGUAGES = new Set(['sh', 'bash', 'shell', 'console', 'zsh', 'shell-session', 'user']);
const PROMPT = /^([$❯] )/u;

// Markdown sources omit prompts so commands copied from GitHub run as-is.
// The site adds them to fences in these languages.
const RENDERED_PROMPTS = new Map([
  ['sh', '$ '],
  ['user', '❯ '],
]);

export function hasPrompts(language) {
  return PROMPT_LANGUAGES.has(language);
}

export function promptLength(lineText) {
  const match = PROMPT.exec(lineText);
  return match ? match[1].length : 0;
}

export function stripPrompts(code) {
  return code
    .split('\n')
    .map((line) => line.slice(promptLength(line)))
    .join('\n');
}

export function addPrompts(code, language) {
  const prompt = RENDERED_PROMPTS.get(language);
  if (!prompt) return code;
  const shell = language === 'sh';
  let continued = false;
  return code
    .split('\n')
    .map((line) => {
      const bare = continued || !line.trim() || (shell && line.startsWith('#')) || promptLength(line) > 0;
      continued = shell && line.endsWith('\\');
      return bare ? line : prompt + line;
    })
    .join('\n');
}
