// @ts-check

const { themes: prismThemes } = require("prism-react-renderer");

// Docusaurus project for the Open Pulse documentation, styled with the SDSC
// UI kit (src/css/custom.css). Two sets of docs:
//
//   content/     main documentation (overview; new guides go here) → <base>
//   epfl-docs/   EPFL deployment docs                               → <base>epfl-docs/
//
// The static landing page lives next to this project in docs/landing/ and is
// assembled with this build at deploy time:
//
//   <site>/          ← docs/landing/            (static HTML landing + browser tools)
//   <site>/docs/     ← docs/docusaurus/build/   (this Docusaurus site)
//
// DOCS_BASE_URL sets where the docs are served:
//   /docs/              local `pnpm start`, openpulse.science, the edge proxy
//   /open-pulse/docs/   GitHub Pages (sdsc-ordes.github.io/open-pulse/)
const baseUrl = process.env.DOCS_BASE_URL || "/docs/";
// The landing lives one level above the docs. On the self-hosted edge proxy
// that URL is the hub instead, which is still the right "back" target.
const landingHref = baseUrl.replace(/docs\/$/, "");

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
          path: "content",
          sidebarPath: require.resolve("./sidebars.js"),
          routeBasePath: "/"
        },
        blog: false,
        pages: false,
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
        id: "epfl",
        path: "epfl-docs",
        routeBasePath: "epfl-docs",
        sidebarPath: require.resolve("./sidebars-epfl.js")
      }
    ],
    [
      // The EPFL docs used to live at the docs root (e.g. <base>getting-started/).
      // Keep those URLs working by redirecting them to <base>epfl-docs/….
      "@docusaurus/plugin-client-redirects",
      {
        createRedirects(existingPath) {
          const marker = "/epfl-docs/";
          const i = existingPath.indexOf(marker);
          if (i === -1) return undefined;
          const rest = existingPath.slice(i + marker.length);
          if (!rest) return undefined; // the old root is now the docs overview
          return [existingPath.slice(0, i) + "/" + rest];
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
          src: "img/logo.svg",
          srcDark: "img/logo-dark.svg"
        },
        items: [
          { type: "docSidebar", sidebarId: "docsSidebar", label: "Overview", position: "left" },
          { type: "docSidebar", sidebarId: "epflSidebar", docsPluginId: "epfl", label: "EPFL deployment", position: "left" },
          { href: landingHref, label: "Open Pulse home", position: "right", target: "_self" },
          { href: "https://github.com/sdsc-ordes/open-pulse", label: "GitHub", position: "right" },
          // SDSC header signature: one filled primary CTA on the right.
          { to: "/epfl-docs/getting-started", label: "Get started", position: "right", className: "navbar__cta" }
        ]
      },
      footer: {
        style: "dark",
        links: [
          {
            title: "Documentation",
            items: [
              { label: "Overview", to: "/" },
              { label: "Getting started", to: "/epfl-docs/getting-started" },
              { label: "Architecture", to: "/epfl-docs/architecture" },
              { label: "Register a node", to: "/epfl-docs/operations/register-a-node" }
            ]
          },
          {
            title: "Community",
            items: [
              { label: "Contributing", to: "/epfl-docs/contributing" },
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
