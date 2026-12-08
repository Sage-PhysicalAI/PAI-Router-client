import type {SidebarsConfig} from '@docusaurus/plugin-content-docs';

const sidebars: SidebarsConfig = {
  apiSidebar: [
    {type: 'category', label: 'Get started', collapsed: false, items: ['introduction', 'installation', 'access', 'tutorials/maas-101']},
    {type: 'category', label: 'Use the Baigong platform', collapsed: false, items: ['platform/getting-started', 'platform/live-view', 'platform/robot-setup', 'platform/models-and-quotas', 'platform/custom-models', 'platform/api', 'platform/troubleshooting']},
    {type: 'category', label: 'Models', collapsed: false, items: ['models/catalog', 'models/compatibility']},
    {type: 'category', label: 'Integration guides', collapsed: false, items: ['guides/cameras', 'guides/state', 'guides/sensors', 'guides/action-chunks', 'guides/control-loop', 'guides/robot-integration', 'guides/safety', 'guides/real-arm', 'guides/plugins', 'guides/testing', 'guides/reliability']},
    {type: 'category', label: 'Python SDK', collapsed: false, items: ['sdk/robot', 'sdk/robot-file', 'sdk/robotctl', 'sdk/catalog', 'sdk/policy-client', 'sdk/messages']},
    {type: 'category', label: 'API reference', collapsed: false, items: ['api/catalog', 'api/session', 'api/observations', 'api/actions', 'api/errors']},
    {type: 'category', label: 'Examples', collapsed: false, items: ['examples/recorded-observation', 'examples/bimanual']},
    {type: 'category', label: 'Help', collapsed: false, items: ['troubleshooting', 'faq', 'development']},
  ],
};

export default sidebars;
