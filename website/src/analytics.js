import ExecutionEnvironment from '@docusaurus/ExecutionEnvironment';
import posthog from 'posthog-js';

if (ExecutionEnvironment.canUseDOM && process.env.NODE_ENV === 'production') {
  posthog.init('phc_zwrpoyZJ6G8A2Y5pVc9R5qaHv5yMf3G4KX3wBbec2pMK', {
    api_host: 'https://us.i.posthog.com',
    defaults: '2026-08-30',
    cookieless_mode: 'always',
    person_profiles: 'never',
    capture_pageview: 'history_change',
    autocapture: false,
    disable_session_recording: true,
    disable_surveys: true,
    advanced_disable_flags: true,
  });
}
