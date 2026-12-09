import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';
import starlightLinksValidator from 'starlight-links-validator';

export default defineConfig({
  site: 'https://thevahidal.github.io',
  base: '/another',
  integrations: [
    starlight({
      title: 'another',
      description: 'A Python backend framework whose handlers are compiled to machine code and served by Rust.',
      logo: { light: './src/assets/logo-light.svg', dark: './src/assets/logo-dark.svg', alt: '' },
      social: [{ icon: 'github', label: 'GitHub', href: 'https://github.com/thevahidal/another' }],
      editLink: { baseUrl: 'https://github.com/thevahidal/another/edit/main/website/' },
      customCss: [
        '@fontsource-variable/bricolage-grotesque',
        '@fontsource-variable/instrument-sans',
        '@fontsource-variable/jetbrains-mono',
        './src/styles/theme.css',
      ],
      components: { Hero: './src/components/Hero.astro' },
      expressiveCode: {
        themes: ['vitesse-dark', 'vitesse-light'],
        defaultProps: { overridesByLang: { 'console,text': { wrap: true } } },
        styleOverrides: {
          borderRadius: '0.5rem',
          borderColor: 'var(--sl-color-gray-5)',
          codeBackground: 'var(--panel)',
          textMarkers: { markBackground: 'var(--mark)', markBorderColor: 'var(--rust)' },
          frames: {
            shadowColor: 'transparent',
            editorTabBarBackground: 'var(--panel)',
            editorTabBarBorderBottomColor: 'var(--sl-color-gray-5)',
            editorActiveTabBackground: 'var(--panel)',
            editorActiveTabIndicatorTopColor: 'transparent',
            editorActiveTabIndicatorBottomColor: 'var(--rust)',
            terminalBackground: 'var(--panel)',
            terminalTitlebarBackground: 'var(--panel)',
            terminalTitlebarBorderBottomColor: 'var(--sl-color-gray-5)',
          },
        },
      },
      // Fails the build on a broken internal link.
      plugins: [starlightLinksValidator()],
      sidebar: [
        'getting-started',
        {
          label: 'Tutorial: a café API',
          items: ['tutorial/menu', 'tutorial/drink', 'tutorial/order'],
        },
        {
          label: 'Guides',
          items: ['guides/inputs', 'guides/validation', 'guides/errors', 'guides/models', 'guides/native', 'guides/migrations', 'guides/testing', 'guides/production', 'guides/asgi'],
        },
        {
          label: 'Connectors',
          items: [
            'connectors/postgres',
            {
              label: 'Tutorial: a blog API',
              items: [
                'connectors/blog/setup',
                'connectors/blog/list-posts',
                'connectors/blog/filters',
                'connectors/blog/one-post',
              ],
            },
          ],
        },
        {
          label: 'Reference',
          items: ['reference/python', 'reference/command', 'reference/limits'],
        },
        {
          label: 'Project',
          items: ['project/how-it-works', 'project/benchmarks', 'project/roadmap', 'project/contributing', 'project/releasing'],
        },
      ],
    }),
  ],
});
