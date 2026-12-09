const {agentKitOverview, architectureOverview, backends, cli, commands, developerToolsOverview, implementationDocs, pluginDocs, conformance, inspector, sdk, sidebarCategory: category, sourceId, workspace} = require('./documentation-sources');
const specification = require('./sidebars-specification');
const doc = (file, label) => ({type: 'doc', id: sourceId(file), ...(label ? {label} : {})});
const commandOverview = commands.directory + '/index.md';
const automationReference = commands.directory + '/automation.md';
const workspaceDoc = (file, label) => doc(workspace.directory + '/' + file, label);

function project({readme, docs, label}) {
  return docs.length
    ? category(label, [doc(readme, 'Overview'), ...docs.map(file => doc(file))])
    : doc(readme, label);
}

module.exports = {
  documentation: [
    doc(implementationDocs + '/overview.md'),
    doc(architectureOverview),
    category('CSP Agent Kit', [
      doc(agentKitOverview, 'Overview'),
      doc(pluginDocs + '/get-started.md'),
      doc(pluginDocs + '/cheatsheet.md', 'Cheatsheet'),
      doc(pluginDocs + '/connect-to-a-store.md'),
      category('Craft workflows', [
        doc(pluginDocs + '/crafts/what-is-a-craft.md'),
        doc(pluginDocs + '/crafts/find-and-use-a-craft.md'),
        doc(pluginDocs + '/crafts/capture-a-craft.md'),
        doc(pluginDocs + '/crafts/share-a-craft.md'),
        doc(pluginDocs + '/crafts/revise-a-craft.md'),
        doc(pluginDocs + '/crafts/search-for-crafts.md'),
        doc(pluginDocs + '/crafts/craft-authoring-guide.md'),
      ]),
      category('Plugin settings', [
        doc(pluginDocs + '/plugin-settings/configure-plugin-features.md', 'Overview'),
        doc(pluginDocs + '/plugin-settings/agent-plugin-hooks.md'),
        doc(pluginDocs + '/plugin-settings/token-usage.md'),
      ]),
      doc(pluginDocs + '/LIMITATIONS.md'),
    ]),
    category(cli.title, [
      doc(cli.readme, 'Overview'),
      category('Workspace', [
        workspaceDoc('layout.md'),
        category('Configuration', [
          workspaceDoc('config.yml.md'),
          workspaceDoc('servers.yml.md'),
          workspaceDoc('stores.yml.md'),
        ]),
        category('Local craft settings', [
          workspaceDoc('preferences.yml.md'),
          workspaceDoc('declines.md', 'Declined crafts'),
        ]),
        category('Auditing', [
          workspaceDoc('set-up-your-auditor.md'),
          workspaceDoc('auditors.yml.md'),
          workspaceDoc('audit-records.md'),
        ]),
        category('Analytics', [
          workspaceDoc('analytics.md'),
          workspaceDoc('csp.craft.loaded.jsonl.md', 'Craft load log'),
          doc(automationReference),
        ]),
        workspaceDoc('diagnose-missing-craft.md'),
      ]),
      category('Commands', [
        doc(commandOverview, 'Overview'),
        ...commands.files.filter(file => file !== commandOverview && file !== automationReference).map(file => doc(file)),
      ]),
    ]),
    category(backends.title, [
      doc(backends.overview, 'Overview'),
      ...backends.components.map(project),
      doc(implementationDocs + '/backends/build-a-backend.md'),
    ]),
    doc(implementationDocs + '/CHANGELOG.md'),
  ],
  tools: [
    doc(developerToolsOverview, 'Overview'),
    category(sdk.title, [
      doc(sdk.readme, 'Overview'),
      doc('sdk/docs/build-a-client.md'),
      doc('sdk/docs/create-and-verify.md'),
      doc('sdk/docs/build-a-backend.md'),
      category('SDK API', [
        doc('sdk/docs/reference.md', 'Overview'),
        doc('sdk/docs/errors.md'),
        doc('sdk/docs/LIMITATIONS.md'),
      ]),
    ]),
    project(inspector),
    project(conformance),
  ],
  ...specification,
};
