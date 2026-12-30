// @ts-check
// `@type` JSDoc annotations allow editor autocompletion and type checking
// (when paired with `@ts-check`).
// There are various equivalent ways to declare your Docusaurus config.
// See: https://docusaurus.io/docs/api/docusaurus-config

import { themes as prismThemes } from 'prism-react-renderer';
import paraAnchor from './src/plugins/para-anchor.js';

/** @type {import('@docusaurus/types').Config} */
const config = {
    title: '禅修班',
    tagline: '学修指南及参考课程进度安排',
    url: 'https://huidengchanxiu.net',
    baseUrl: '/',
    onBrokenLinks: 'ignore',
    onBrokenAnchors: 'ignore',
    markdown: {
        hooks: {
            onBrokenMarkdownLinks: 'ignore',
        },
    },
    favicon: 'img/favicon.ico',
    organizationName: 'huidengvan', // Usually your GitHub org/user name.
    projectName: 'huidengchanxiu', // Usually your repo name.
    i18n: {
        defaultLocale: 'zh-Hans',
        locales: ['zh-Hans'],
    },
    headTags: [
        {
            tagName: 'script',
            attributes: { type: 'text/javascript' },
            innerHTML: `(function(){try{var s=parseInt(localStorage.getItem('readerFontSize'),10);if(s>=12&&s<=36){document.documentElement.style.setProperty('--reader-font-size',s+'px');}}catch(e){}})();`,
        },
        {
            tagName: 'link',
            attributes: { rel: 'manifest', href: '/manifest.json' },
        },
        {
            tagName: 'link',
            attributes: { rel: 'apple-touch-icon', href: '/img/hdlogo.png' },
        },
        {
            tagName: 'meta',
            attributes: { name: 'apple-mobile-web-app-capable', content: 'yes' },
        },
        {
            tagName: 'meta',
            attributes: { name: 'mobile-web-app-capable', content: 'yes' },
        },
        {
            tagName: 'meta',
            attributes: { name: 'apple-mobile-web-app-title', content: '禅修班' },
        },
        {
            tagName: 'meta',
            attributes: { name: 'apple-mobile-web-app-status-bar-style', content: 'default' },
        },
        {
            tagName: 'meta',
            attributes: { name: 'theme-color', content: '#2e8555' },
        },
    ],

    presets: [
        [
            'classic',
            /** @type {import('@docusaurus/preset-classic').Options} */
            ({
                docs: {
                    sidebarPath: './sidebars.js',
                },

                theme: {
                    customCss: './src/css/custom.css',
                },
            }),
        ],
    ],
    plugins: [
        // /video 及其下的短地址（/video/b1/1-01）都交给同一个播放页，短地址在浏览器里解析
        function videoRoute() {
            return {
                name: 'video-route',
                async contentLoaded({ actions }) {
                    actions.addRoute({
                        path: '/video',
                        exact: false,
                        component: '@site/src/components/SubtitleContext/VideoPage.jsx',
                    });
                },
            };
        },
        [
            '@docusaurus/plugin-content-docs',
            {
                id: 'wsb',
                path: 'wsb',
                routeBasePath: 'wsb',
                sidebarPath: require.resolve('./sidebars.js'),
                rehypePlugins: [paraAnchor],
            },
        ],
        [
            '@docusaurus/plugin-content-docs',
            {
                id: 'books',
                path: 'books',
                routeBasePath: 'books',
                sidebarPath: require.resolve('./sidebars.js'),
                rehypePlugins: [paraAnchor],
            },
        ],
        [
            '@docusaurus/plugin-content-docs',
            {
                id: 'refs',
                path: 'refs',
                routeBasePath: 'refs',
                sidebarPath: require.resolve('./sidebars.js'),
                rehypePlugins: [paraAnchor],

            },
        ],
        [
            '@docusaurus/plugin-content-docs',
            {
                id: '4jx',
                path: '4jx',
                routeBasePath: '4jx',
                sidebarPath: require.resolve('./sidebars.js'),
                rehypePlugins: [paraAnchor],
            },
        ],
        [
            '@docusaurus/plugin-content-docs',
            {
                id: '5jx',
                path: '5jx',
                routeBasePath: '5jx',
                sidebarPath: require.resolve('./sidebars.js'),
                rehypePlugins: [paraAnchor],
            },
        ],
    ],
    themes: [],
    themeConfig:
    /** @type {import('@docusaurus/preset-classic').ThemeConfig} */
    {
        docs: {
            sidebar: {
                hideable: true,
                autoCollapseCategories: true,
            },
        },
        // algolia: {
        //     // Algolia 提供的应用 ID
        //     appId: 'YZCX64HE2F',
        //     //  公开 API 密钥：提交它没有危险
        //     apiKey: '9da5cd9155e50fff844a06f84e3ee642',
        //     indexName: 'hdcx',
        //     // 可选：见下文
        //     contextualSearch: false,
        //     // 可选: Algolia 搜索参数
        //     searchParameters: {},
        //     // 可选: 搜索页面的路径，默认启用(可用`false`禁用)
        //     searchPagePath: 'search',
        // },
        navbar: {
            title: '禅修班',
            logo: {
                alt: 'HuidengVan',
                src: 'img/hdlogo.png',
            },
            hideOnScroll: true,
            items: [
                {
                    type: 'doc',
                    docId: 'intro',
                    position: 'left',
                    label: '学修指南',
                },
                {
                    type: 'doc',
                    docId: 'b1/1-01',
                    docsPluginId: 'books',
                    position: 'left',
                    label: '课程法本',
                },
                {
                    type: 'doc',
                    docId: 'index',
                    docsPluginId: 'refs',
                    position: 'left',
                    label: '参考法本',
                },
                {
                    type: 'doc',
                    docId: 'book1',
                    docsPluginId: 'wsb',
                    position: 'left',
                    label: '闻思班',
                },
                {
                    type: 'doc',
                    docId: '1xm',
                    docsPluginId: '4jx',
                    position: 'left',
                    label: '四加行',
                },
                {
                    type: 'doc',
                    docId: '1gy',
                    docsPluginId: '5jx',
                    position: 'left',
                    label: '五加行',
                },
                {
                    to: '/search',
                    position: 'right',
                    className: 'header-search-link',
                    'aria-label': '搜索',
                    html: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align: middle;"><circle cx="11" cy="11" r="8"></circle><line x1="21" y1="21" x2="16.65" y2="16.65"></line></svg>',
                },
            ],
        },
        footer: {
            style: 'light',
            links: [
                {
                    title: 'Docs',
                    items: [
                        {
                            label: '学修指南',
                            to: '/docs/intro',
                        },
                    ],
                },
                {
                    title: 'Links',
                    items: [
                        {
                            label: '慧灯小组温哥华',
                            href: 'https://www.huidengvan.com',
                        }
                    ],
                },
            ],
            copyright: `慧灯小组温哥华（huidengvan.com / huidengvan@gmail.com）发心制作. Built with Docusaurus. ${new Date().getFullYear()} `,
        },
        prism: {
            theme: prismThemes.github,
            darkTheme: prismThemes.dracula,
        },
    },
};

export default config;
