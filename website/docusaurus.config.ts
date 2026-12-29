import type {Config} from '@docusaurus/types';
import type * as Preset from '@docusaurus/preset-classic';
import {themes, type PrismTheme} from 'prism-react-renderer';

const lightCodeTheme: PrismTheme = {
  plain: {color: '#24292f', backgroundColor: '#f6f8fa'},
  styles: [
    {types: ['comment', 'prolog', 'doctype', 'cdata'], style: {color: '#626d7b'}},
    {types: ['punctuation', 'operator'], style: {color: '#57606a'}},
    {types: ['keyword', 'atrule', 'attr-name', 'selector'], style: {color: '#6639ba'}},
    {types: ['string', 'char', 'attr-value'], style: {color: '#0a3069'}},
    {types: ['number', 'boolean', 'constant', 'variable', 'property', 'symbol', 'entity', 'url', 'regex'], style: {color: '#0550ae'}},
    {types: ['function', 'class-name', 'function-variable', 'tag'], style: {color: '#8250df'}},
  ],
};

const config: Config = {
  title: 'Sage Baigong',
  tagline: 'Hosted inference for robot policies',
  favicon: 'img/mark.svg',
  url: process.env.DOCS_URL || 'https://pai-router.shlab.org.cn',
  baseUrl: process.env.DOCS_BASE_URL || '/',
  trailingSlash: true,
  organizationName: 'PJ-EAI',
  projectName: 'MaaS-client',
  onBrokenLinks: 'throw',
  onBrokenAnchors: 'throw',
  markdown: {hooks: {onBrokenMarkdownLinks: 'throw'}},
  i18n: {
    defaultLocale: 'en',
    locales: ['en', 'zh-CN'],
    localeConfigs: {
      en: {label: 'English', htmlLang: 'en'},
      'zh-CN': {label: '简体中文', htmlLang: 'zh-CN'},
    },
  },
  presets: [['classic', {
    docs: {path: '../docs', sidebarPath: './sidebars.ts', showLastUpdateAuthor: false, showLastUpdateTime: false},
    blog: false,
    theme: {customCss: './src/css/custom.css'},
    sitemap: false,
  } satisfies Preset.Options]],
  themes: [['@easyops-cn/docusaurus-search-local', {
    hashed: true,
    language: ['en', 'zh'],
    indexBlog: false,
    indexPages: false,
    docsDir: '../docs',
    docsRouteBasePath: '/docs',
    highlightSearchTermsOnTargetPage: true,
  }]],
  themeConfig: {
    image: 'img/social.svg',
    colorMode: {defaultMode: 'light', disableSwitch: true, respectPrefersColorScheme: false},
    navbar: {
      title: 'Sage Baigong',
      logo: {alt: '', src: 'img/mark.svg', width: 29, height: 25},
      items: [
        {type: 'docSidebar', sidebarId: 'apiSidebar', label: 'Documentation', position: 'left'},
        {to: '/docs/models/catalog', label: 'Models', position: 'left'},
        {to: '/docs/api/session', label: 'API reference', position: 'left'},
        {type: 'search', position: 'right'},
        {type: 'localeDropdown', position: 'right'},
      ],
    },
    footer: {
      style: 'light',
      links: [
        {label: 'Get started', to: '/docs/tutorials/maas-101'},
        {label: 'Python SDK', to: '/docs/sdk/robot'},
        {label: 'API reference', to: '/docs/api/session'},
      ],
      copyright: 'Sage Baigong · Robot policy inference API',
    },
    prism: {theme: lightCodeTheme, darkTheme: themes.vsDark, additionalLanguages: ['python', 'bash', 'json', 'yaml']},
  } satisfies Preset.ThemeConfig,
};

export default config;
