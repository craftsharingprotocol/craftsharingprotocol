// @ts-check

const {resolve} = require('node:path');
const {agentKitOverview, backends, checkoutRepository, cli, cliSchemaDirectory, commands, documentationRoutes, documentationSections, guides, pluginDocs, conformance, inspector, publicationIncludes, parseFrontMatter, preprocessor, sdk, sourceRoute, specificationPages} = require('./documentation-sources');
const {snapshotRoot, specFileRoute, websiteSpecification} = require('./plugins/specification/versions');
const {discordUrl, repositoryUrl, siteUrl: defaultSiteUrl} = require('./site_links.json');
const [, organizationName, projectName] = new URL(repositoryUrl).pathname.split('/');
const specification = websiteSpecification();
const siteTitle = 'Craft Sharing Protocol';
const siteUrl = new URL(process.env.CSP_SITE_URL ?? defaultSiteUrl);
const baseUrl = siteUrl.pathname.replace(/\/$/, '') + '/';
const licenseUrl = sourceRoute(resolve(__dirname, '..', 'LICENSE'));
const {documentation, specification: specificationSection, tools} = documentationSections;
const searchSuggestions = [
  {label: 'Get started with CSP Agent Kit', to: sourceRoute(resolve(__dirname, '..', pluginDocs, 'get-started.md'))},
  {label: 'Protocol specification', to: specFileRoute('spec/protocol.md', specificationSection.to)},
  {label: 'CLI command reference', to: commands.route},
  {label: backends.title, to: backends.route},
];
const headerCommunityLinks = [
  {href: discordUrl, label: 'Discord', className: 'header-icon-link header-discord-link', 'aria-label': 'Join the CSP Discord'},
  {href: repositoryUrl, label: 'GitHub', className: 'header-icon-link header-github-link', 'aria-label': 'GitHub repository'},
];

/** @type {import('@docusaurus/types').Config} */
const config = {
  title: siteTitle,
  customFields: {documentationSections, licenseUrl, repository: checkoutRepository(), searchSuggestions},
  favicon: 'favicon.svg',
  staticDirectories: ['static', '../docs/assets', '../' + cliSchemaDirectory, '.generated-md', '.generated-spec-schemas'],
  organizationName,
  projectName,
  url: siteUrl.origin,
  baseUrl,
  trailingSlash: false,
  markdown: {parseFrontMatter, preprocessor},
  onBrokenLinks: 'throw',
  onBrokenAnchors: 'throw',
  clientModules: [require.resolve('./src/analytics.js')],
  plugins: [
    [
      require.resolve('@easyops-cn/docusaurus-search-local'),
      {
        docsDir: [
          ...guides.map(topic => '../' + topic.directory),
          '../' + snapshotRoot,
        ],
        docsRouteBasePath: [...documentationRoutes, specificationSection.to],
        indexBlog: false,
        searchBarShortcut: false,
        explicitSearchResultPath: true,
      },
    ],
    [require.resolve('./plugins/llms-txt'), {specificationViews: specification.views}],
    require.resolve('./plugins/specification'),
    require.resolve('./plugins/docs-sidebar-breakpoint'),

  ],
  themeConfig: {
    image: 'media/csp-social-card.png',
    docs: {
      sidebar: {
        hideable: true,
      },
    },
    footer: {
      logo: {
        alt: siteTitle,
        src: 'logos/protocol/craft-sharing-protocol-banner-cropped.svg',
        href: '/',
        width: 182,
        height: 21,
      },
      links: [
        {
          title: specificationSection.label,
          items: [
            {label: 'Data Model', to: specFileRoute('spec/data-model.md', specificationSection.to)},
            {label: 'Protocol', to: specFileRoute('spec/protocol.md', specificationSection.to)},
            {label: 'Conformance Tests', to: specFileRoute('conformance/README.md', specificationSection.to)},
          ],
        },
        {
          title: 'Tools',
          items: [
            {label: sdk.label, to: sdk.route},
            {label: inspector.label, to: inspector.route},
            {label: conformance.label, to: conformance.route},
          ],
        },
        {
          title: documentation.label,
          items: [
            {label: 'CSP Agent Kit', to: sourceRoute(resolve(__dirname, '..', agentKitOverview))},
            {label: cli.title, to: cli.readmeRoute},
            {label: backends.title, to: backends.route},
          ],
        },
        {
          title: 'Community',
          items: [
            {label: 'GitHub', href: repositoryUrl},
            {label: 'Issues', href: `${repositoryUrl}/issues`},
            {label: 'Discord', href: discordUrl},
          ],
        },
      ],
      copyright: `
        <span>© ${new Date().getFullYear()} ServiceNow, Inc.</span>
        <a href="${licenseUrl}">Apache 2.0 License</a>
        <a href="${baseUrl}llms.txt">llms.txt</a>
      `,
    },
    navbar: {
      title: siteTitle,
      logo: {
        alt: '',
        src: 'logos/protocol/craft-sharing-protocol.svg',
        width: 32,
        height: 32,
      },
      items: [
        {
          to: '/',
          label: 'Home',
          exact: true,
          position: 'left',
        },
        {
          ...specificationSection,
          position: 'left',
        },
        {
          type: 'docSidebar',
          sidebarId: 'tools',
          label: tools.label,
          position: 'left',
        },
        {
          ...documentation,
          position: 'left',
        },
        {
          to: '/community',
          label: 'Community',
          position: 'left',
        },
        {
          type: 'search',
          position: 'right',
        },
        ...headerCommunityLinks.map(({label, ...link}) => ({...link, position: 'right'})),
        {type: 'custom-utilities', position: 'right', links: headerCommunityLinks},
      ],
    },
  },
  presets: [
    [
      'classic',
      /** @type {import('@docusaurus/preset-classic').Options} */
      ({
        docs: {
          path: '..',
          include: [...publicationIncludes, ...specificationPages(specification.views)],
          routeBasePath: '/',
          sidebarPath: require.resolve('./sidebars-documentation.js'),
          sidebarCollapsible: true,
          beforeDefaultRemarkPlugins: [
            require('./plugins/specification/remark-stable-anchors'),
            require('./plugins/specification/remark-artifact-links'),
            require('./plugins/remark-command-examples'),
          ],
        },
        blog: false,
        theme: {
          customCss: require.resolve('./src/css/custom.css'),
        },
      }),
    ],
  ],
};

module.exports = config;
