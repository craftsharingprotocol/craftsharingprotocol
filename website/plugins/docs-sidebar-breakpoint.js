const {compactNavigationMaxWidth} = require('../src/navigation-breakpoints');

const classicSidebarStyles = /[\\/]@docusaurus[\\/]theme-classic[\\/](?:src|lib)[\\/]theme[\\/](?:DocRoot[\\/]Layout|DocSidebar[\\/]Desktop)[\\/]/;

module.exports = function docsSidebarBreakpoint() {
  return {
    name: 'csp-docs-sidebar-breakpoint',
    configurePostCss(options) {
      options.plugins.push({
        postcssPlugin: 'csp-docs-sidebar-breakpoint',
        Once(root) {
          // Keep the theme's sidebar layout and controls at the same breakpoint as the docs sidebar renderer.
          if (!classicSidebarStyles.test(root.source?.input.file ?? '')) return;
          root.walkAtRules('media', rule => {
            if (rule.params === '(min-width: 997px)') {
              rule.params = `(min-width: ${compactNavigationMaxWidth + 1}px)`;
            }
          });
        },
      });
      return options;
    },
  };
};
