/*
 * Dashboard settings
 * ------------------
 * Edit this file to point the dashboard at your own group of institutions.
 * Everything here is sent to the browser, so anyone visiting the page can read it.
 */
window.DASHBOARD_CONFIG = {
  // Shown in the browser tab and the page header
  title: "Rowan Research & Publishing Dashboard",

  // Short name for the group, used in headings such as "SEC Collaboration Heatmap"
  groupName: "Rowan University",

  // Label for the option that combines every institution below
  allInstitutionsLabel: "All Selected Institutions",

  // Sent to OpenAlex with each request so they can contact you about heavy usage.
  // Use an address you are comfortable sharing with OpenAlex.
  contactEmail: "rdw@rowan.edu",

  // Optional OpenAlex API key (https://openalex.org/settings/api).
  // Without one, OpenAlex allows roughly 1,000 requests per day per IP address.
  // Anything put here is visible to every visitor; a server-side proxy is safer.
  openAlexApiKey: "",

  // Optional Google Analytics 4 measurement ID, e.g. "G-XXXXXXXXXX". Leave empty to disable.
  googleAnalyticsId: "",

  // Earliest year offered in the year filters
  minYear: 2023,

  // Optional image shown at the top of the UN SDGs tab, e.g. "images/un_sdgs.png".
  // Leave empty to hide it. Check the UN's usage guidelines before using their SDG graphics.
  sdgImage: "",

  // Institutions to include. Find OpenAlex IDs at https://openalex.org (search an institution;
  // the ID starts with "I"). Colors are used for the institution badge and benchmark chart.
  institutions: [
    { name: "Rowan University", id: "I44265643", color: "#531914" },
    { name: "Cooper Medical School of Rowan University", id: "I4210089330", color: "#D21242" },
  ]
};
