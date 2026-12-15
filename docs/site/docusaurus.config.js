// @ts-check

const { themes: prismThemes } = require("prism-react-renderer");

// Docusaurus setup for the Open Pulse docs, styled with the SDSC UI kit
// (src/css/custom.css). Two sets of docs:
//
//   docs/general/       general documentation       → <base>general/
//   docs/development/   development documentation   → <base>development/
//
// <base> itself redirects to the general docs (src/pages/index.js). Folder
// layout and how the landing and this build are assembled: docs/README.md.
//
// DOCS_BASE_URL sets where the docs are served:
//   /docs/              local dev (node scripts/dev-site.mjs), openpulse.science
//   /open-pulse/docs/   GitHub Pages (sdsc-ordes.github.io/open-pulse/)
const baseUrl = process.env.DOCS_BASE_URL || "/docs/";
// The landing lives one level above the docs.
const landingHref = baseUrl.replace(/docs\/$/, "");
// Docusaurus prefixes baseUrl to every protocol-less link, so links that leave
// the docs (to the landing) are written as raw HTML items instead.
const landingLink = (path, label, cls) => `<a href="${landingHref}${path}" class="${cls}">${label}</a>`;
const navLink = "navbar__item navbar__link";

/** @type {import('@docusaurus/types').Config} */
const config = {
  title: "Open Pulse Docs",
  tagline: "Monitoring the living communities behind Open Science software.",
  favicon: "img/favicon.svg",

  // DOCS_SITE_URL lets a deploy target with its own domain (e.g. the
  // openpulse.science org site) emit correct canonical/sitemap URLs.
  url: process.env.DOCS_SITE_URL || "https://sdsc-ordes.github.io",
  baseUrl,

  organizationName: "sdsc-ordes",
  projectName: "open-pulse",

  onBrokenLinks: "throw",
  markdown: {
    mermaid: true,
    hooks: {
      onBrokenMarkdownLinks: "throw"
    }
  },

  themes: ["@docusaurus/theme-mermaid"],

  // SDSC typography: Space Grotesk (headings) + Switzer (body and UI).
  headTags: [
    { tagName: "link", attributes: { rel: "preconnect", href: "https://fonts.googleapis.com" } },
    { tagName: "link", attributes: { rel: "preconnect", href: "https://fonts.gstatic.com", crossorigin: "true" } },
    {
      tagName: "link",
      attributes: {
        rel: "stylesheet",
        href: "https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap"
      }
    },
    {
      tagName: "link",
      attributes: {
        rel: "stylesheet",
        href: "https://api.fontshare.com/v2/css?f[]=switzer@400,500,600,700&display=swap"
      }
    }
  ],

  i18n: {
    defaultLocale: "en",
    locales: ["en"]
  },

  presets: [
    [
      "classic",
      /** @type {import('@docusaurus/preset-classic').Options} */
      ({
        docs: {
          path: "../general",
          sidebarPath: require.resolve("./sidebars.js"),
          routeBasePath: "general"
        },
        blog: false,
        theme: {
          customCss: require.resolve("./src/css/custom.css")
        }
      })
    ]
  ],

  plugins: [
    [
      "@docusaurus/plugin-content-docs",
      {
        id: "development",
        path: "../development",
        routeBasePath: "development",
        sidebarPath: require.resolve("./sidebars-development.js")
      }
    ],
    [
      // The development docs used to live at the docs root (e.g.
      // <base>getting-started). Keep those URLs working.
      "@docusaurus/plugin-client-redirects",
      {
        createRedirects(existingPath) {
          const prefix = "/development/";
          if (!existingPath.startsWith(prefix) || existingPath === prefix) return undefined;
          return [`/${existingPath.slice(prefix.length)}`];
        }
      }
    ]
  ],

  themeConfig:
    /** @type {import('@docusaurus/preset-classic').ThemeConfig} */
    ({
      colorMode: {
        defaultMode: "light",
        respectPrefersColorScheme: true
      },
      docs: {
        sidebar: { hideable: true }
      },
      navbar: {
        title: "Open Pulse",
        logo: {
          alt: "",
          href: "/general/",
          src: "img/logo.svg",
          srcDark: "img/logo-dark.svg"
        },
        items: [
          { type: "docSidebar", sidebarId: "docsSidebar", label: "General", position: "left" },
          {
            type: "docSidebar",
            sidebarId: "developmentSidebar",
            docsPluginId: "development",
            label: "Development",
            position: "left"
          },
          { type: "html", position: "right", value: landingLink("", "Open Pulse home", navLink) },
          { href: "https://github.com/sdsc-ordes/open-pulse", label: "GitHub", position: "right" },
          // SDSC header signature: one filled primary CTA on the right.
          { type: "html", position: "right", value: landingLink("#get-started", "Get started", `${navLink} navbar__cta`) }
        ]
      },
      footer: {
        style: "dark",
        links: [
          {
            title: "Documentation",
            items: [
              { label: "General", to: "/general/" },
              { label: "Development", to: "/development/" },
              { html: landingLink("#get-started", "Get started", "footer__link-item") },
              { html: landingLink("node-builder/", "Add your node", "footer__link-item") }
            ]
          },
          {
            title: "Community",
            items: [
              { label: "Contributing", href: "https://github.com/sdsc-ordes/open-pulse/blob/main/CONTRIBUTING.md" },
              { label: "sdsc-ordes on GitHub", href: "https://github.com/sdsc-ordes" },
              { label: "EPFL-Open-Science on GitHub", href: "https://github.com/EPFL-Open-Science" }
            ]
          },
          {
            title: "Contact",
            items: [
              { label: "carlos.vivarrios@epfl.ch", href: "mailto:carlos.vivarrios@epfl.ch" },
              { label: "aruni.senaratne@epfl.ch", href: "mailto:aruni.senaratne@epfl.ch" }
            ]
          }
        ],
        copyright:
          "Open Pulse is a shared project between the Swiss Data Science Center (SDSC) and EPFL Open Science."
      },
      prism: {
        theme: prismThemes.github,
        darkTheme: prismThemes.vsDark,
        additionalLanguages: ["bash", "yaml"]
      }
    })
};

module.exports = config;
