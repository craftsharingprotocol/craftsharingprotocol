// Generate source URL and CSP address patterns from RFC 3986 and RFC 8089.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const pchar = "(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2})";
const safePchar = "(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%(?!2[fF]|5[cC]|00)[0-9A-Fa-f]{2})";
const regName = "[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*";
const h16 = '[0-9A-Fa-f]{1,4}';
const decOctet = '(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])';
const ipv4 = `(?:${decOctet}\\.){3}${decOctet}`;
const ls32 = `(?:${h16}:${h16}|${ipv4})`;

// The nine IPv6address alternatives in RFC 3986 section 3.2.2.
const ipv6Parts = [`(?:${h16}:){6}${ls32}`, `::(?:${h16}:){5}${ls32}`];
const tails = [
  `(?:${h16}:){4}${ls32}`, `(?:${h16}:){3}${ls32}`, `(?:${h16}:){2}${ls32}`,
  `${h16}:${ls32}`, ls32, h16, '',
];
for (const [leading, tail] of tails.entries()) {
  ipv6Parts.push(`(?:(?:${h16}:){0,${leading}}${h16})?::${tail}`);
}
const ipv6 = `(?:${ipv6Parts.join('|')})`;
const ipvFuture = "[vV][0-9A-Fa-f]+\\.[A-Za-z0-9._~!$&'()*+,;=:-]+";
const host = `(?:${regName}|\\[(?:${ipv6}|${ipvFuture})\\])`;
const sourceRegName = "(?:[A-Za-z0-9._~!$&'()*+,;=-]|%[0-9A-Fa-f]{2})*";
const sourceHost = `(?:${sourceRegName}|\\[(?:${ipv6}|${ipvFuture})\\])`;
const sourceUserInfo = "(?:[A-Za-z0-9._~!$&'()*+,;=:-]|%[0-9A-Fa-f]{2})*";
const sourceAuthority = `(?:${sourceUserInfo}@)?${sourceHost}(?::[0-9]*)?`;
const sourceUrl = `[A-Za-z][A-Za-z0-9+.-]*:(?!//(?:[?#]|$))(?=[^?#])(?://${sourceAuthority}(?:/(?:${pchar}|/)*)?|(?!//)(?:${pchar}|/)*)(?:\\?(?:${pchar}|[/?])*)?(?:#(?:${pchar}|[/?])*)?`;
const loopback = `(?:localhost|127(?:\\.${decOctet}){3}|\\[::1\\])`;
const templateChar = `(?:${pchar}|\\{location\\})`;
const httpEndpoint = `(?:https://${host}|http://${loopback})(?::[0-9]+)?(?:/(?:${templateChar}|/)*)?(?:\\?(?:${templateChar}|[/?])*)?(?:#(?:${templateChar}|[/?])*)?`;
const segment = `(?!(?:\\.|%2[eE]){1,2}(?:/|#|$))${safePchar}+`;
const pathAbsolute = `/(?:${segment}(?:/${segment})*)?`;
const cspPrefix = '[cC][sS][pP]\\+';
const fileScheme = `${cspPrefix}[fF][iI][lL][eE]:`;
const httpsScheme = `${cspPrefix}[hH][tT][tT][pP][sS]:`;
const fileUri = `${fileScheme}(?://(?:${host})?)?${pathAbsolute}`;
const httpsUri = `${httpsScheme}//(?=[^/:])${host}(?::[0-9]+)?${pathAbsolute}`;
const backendUri = `${cspPrefix}[A-Za-z][A-Za-z0-9+.-]*://(?:${pchar}*/)+${pchar}*`;
const storeUri = `(?:${fileUri}|${httpsUri}|(?!${fileScheme}|${httpsScheme})${backendUri})`;
const end = String.raw`(?![\s\S])`;

function unanchor(pattern) {
  const suffix = pattern.endsWith('$') ? '$' : end;
  assert.ok(pattern.startsWith('^') && pattern.endsWith(suffix));
  return pattern.slice(1, -suffix.length);
}

function generate(schemaDir) {
  const files = ['common.schema.json', '../openrpc-src.json', 'backend_registration.schema.json', 'evidence.schema.json'];
  const sources = files.map(name => fs.readFileSync(path.join(schemaDir, name), 'utf8'));
  const documents = sources.map(source => JSON.parse(source));
  const craftId = unanchor(documents[0].$defs.CraftId.pattern);
  const integrity = JSON.parse(fs.readFileSync(path.join(schemaDir, 'integrity_manifest.schema.json'), 'utf8'));
  const digest = unanchor(integrity.$defs.Digest.pattern);
  const patterns = {
    AbsoluteUrl: `^${sourceUrl}${end}`,
    StoreUri: `^${storeUri}${end}`,
    StoreUriPrefix: `^(?:${fileScheme}//(?:${host})?/(?:${segment}(?:/${segment})*/?)?|${httpsScheme}//${host}(?::[0-9]+)?(?:/${segment})*/?|(?:${fileScheme}|${httpsScheme})//|(?!${fileScheme}|${httpsScheme})${cspPrefix}[A-Za-z][A-Za-z0-9+.-]*://(?:${pchar}+(?:/${pchar}+)*/?)?)${end}`,
    CraftUri: `^${storeUri}#${craftId}(@${digest})?${end}`,
    PinnedCraftUri: `^${storeUri}#${craftId}@${digest}${end}`,
    HttpEndpoint: `^${httpEndpoint}${end}`,
  };
  return files.map((name, index) => {
    const definitions = name === "store_metadata.schema.json"
      ? {StoreUri: documents[index].properties.uri}
      : documents[index].$defs || documents[index].components.schemas;
    let content = sources[index];
    for (const [type, pattern] of Object.entries(patterns)) {
      const definition = definitions[type];
      if (!definition || definition.$ref) continue;
      assert.equal(typeof definition.pattern, 'string');
      // Preserve formatting and handwritten fields outside the generated patterns.
      content = content.replaceAll(JSON.stringify(definition.pattern), () => JSON.stringify(pattern));
    }
    return [name, content];
  });
}

module.exports = generate;

if (require.main === module) {
  const [schemaDir, sdkOutput, ...extra] = process.argv.slice(2);
  assert.ok(schemaDir && extra.length === 0, 'Usage: node scripts/generate-uri-schemas.js <schema-directory> [sdk-output]');
  const schemas = new Map(generate(schemaDir));
  for (const [name, content] of schemas) {
    fs.writeFileSync(path.join(schemaDir, name), content);
  }
  if (sdkOutput) {
    const {pattern} = JSON.parse(schemas.get('common.schema.json')).$defs.StoreUriPrefix;
    const lines = pattern.match(/.{1,96}/g).map(part => `    ${JSON.stringify(part)}\n`);
    const header = '"""URI patterns generated by make spec-uri-schemas."""\n\n';
    fs.writeFileSync(sdkOutput, `${header}STORE_URI_PREFIX = (\n${lines.join('')})\n`);
  }
}
