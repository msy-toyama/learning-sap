const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const [siteDir, corpusFile, mode = ''] = process.argv.slice(2);
if (!siteDir || !corpusFile || !['', '--verify'].includes(mode)) {
  throw new Error('Usage: node scripts/build-audio.cjs SITE_DIR CORPUS_JSON [--verify]');
}

const html = fs.readFileSync('index.html', 'utf8');
const helpers = html.match(/<script id="audio-keys">\s*([\s\S]+?)<\/script>/)?.[1];
const { speechText, speechKey, VOICE_SAMPLE, AUDIO_VERSION, wordRE } = vm.runInNewContext(
  `${helpers}\n;({ speechText, speechKey, VOICE_SAMPLE, AUDIO_VERSION, wordRE })`
);
const data = name => JSON.parse(html.match(new RegExp(`^const ${name}=(.+);$`, 'm'))[1]);
const { chapters, phrases, grammar, email, formulas } = data('DATA');
const register = data('REGISTER');
const variants = data('REQUEST_PAIRS');
const lexicon = data('WORDLEX');
const phrasesToRead = [VOICE_SAMPLE];
for (const chapter of chapters) {
  phrasesToRead.push(chapter.guide.en, ...chapter.guide.chunks);
  if (chapter.worked) phrasesToRead.push(chapter.worked.en);
  for (const [term, , example] of chapter.items) phrasesToRead.push(term, example);
  for (const scene of chapter.scenes) {
    if (scene.context) phrasesToRead.push(scene.context);
    for (const [, turn] of scene.items) phrasesToRead.push(turn);
  }
  const { rows, extra } = register[chapter.id];
  for (const [colleague, , client] of [...rows, ...extra]) phrasesToRead.push(colleague, client);
  for (const column of [0, 2]) phrasesToRead.push(rows.map(row => row[column]).join(' '));
}
for (const [colleague, , client] of Object.values(variants)) phrasesToRead.push(colleague, client);
for (const lesson of [...phrases, ...grammar]) {
  for (const [example] of lesson.items) phrasesToRead.push(example);
}
for (const { subject, en } of email) phrasesToRead.push(subject, en);
for (const [term, , , , example] of formulas) phrasesToRead.push(term, example);

const sentences = new Intl.Segmenter('en', { granularity: 'sentence' });
const clips = new Map();
function add(text, kind) {
  const normalized = speechText(text);
  if (!normalized) return;
  const id = speechKey(normalized);
  const existing = clips.get(id);
  if (existing && existing.text !== normalized) throw new Error(`Audio key collision: ${id}`);
  if (!existing) clips.set(id, { id, text: normalized, kind });
}
for (const text of phrasesToRead) add(text, 'lesson');
for (const text of phrasesToRead) {
  const parts = [...sentences.segment(text)];
  if (parts.length > 1) for (const { segment } of parts) add(segment, 'sentence');
}
const wordContexts = [...phrasesToRead, ...Object.keys(data('WORDTAGS')), ...Object.keys(data('WORDFORMS'))];
for (const text of wordContexts) for (const token of text.matchAll(wordRE)) add(token[0], 'word');
for (const [word, entries] of Object.entries(lexicon)) {
  add(word, 'word');
  for (const [, , synonyms] of entries) for (const synonym of synonyms) add(synonym, 'word');
}
// Dictionary meanings can offer a context-specific synonym outside the lexicon.
for (const match of html.matchAll(/return n\('[^'\n]+', (\[[^\]\n]*\])\);/g)) {
  for (const synonym of match[1].matchAll(/'([^'\n]+)'/g)) add(synonym[1], 'word');
}

const sorted = Array.from(clips.values()).sort((a, b) => a.id.localeCompare(b.id));
fs.mkdirSync(path.dirname(corpusFile), { recursive: true });
fs.writeFileSync(corpusFile, JSON.stringify(sorted));
if (mode === '--verify') {
  for (const voice of ['us-f', 'us-m', 'uk-f', 'uk-m']) {
    for (const { id } of sorted) {
      const clip = path.join(siteDir, 'audio', AUDIO_VERSION, voice, `${id}.mp3`);
      if (!fs.existsSync(clip) || fs.statSync(clip).size < 400) throw new Error(`Missing audio: ${clip}`);
    }
  }
}
fs.mkdirSync(siteDir, { recursive: true });
fs.copyFileSync('.nojekyll', path.join(siteDir, '.nojekyll'));
const index = JSON.stringify(sorted.map(clip => clip.id));
const placeholder = '<script type="application/json" id="audio-index">[]</script>';
if (!html.includes(placeholder)) throw new Error('Missing audio index placeholder');
fs.writeFileSync(path.join(siteDir, 'index.html'), html.replace(placeholder, placeholder.replace('[]', index)));
console.log(`${sorted.length} unique clips per voice:`, Object.fromEntries(
  ['lesson', 'sentence', 'word'].map(kind => [kind, sorted.filter(clip => clip.kind === kind).length])
));
