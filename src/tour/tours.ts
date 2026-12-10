// Guided tours for new users. A step points at one or more elements marked
// with data-tour="..." in the page; a step with no target shows in the
// middle of the screen. Steps whose element is not on screen (no data yet,
// a section that is turned off) are skipped automatically.

export type Placement = 'auto' | 'top' | 'bottom' | 'left' | 'right';

export interface TourStep {
  /** data-tour value(s). Several values highlight the area around all of them. */
  target?: string | string[];
  title: string;
  body: string;
  placement?: Placement;
  icon?: string;
}

export interface Tour {
  id: string;
  label: string;
  steps: TourStep[];
}

/** The first-sign-in tour of the app shell. */
export const welcomeTour = (name: string): Tour => ({
  id: 'welcome',
  label: 'Welcome tour',
  steps: [
    {
      icon: 'fa-hand-sparkles',
      title: `Welcome${name ? `, ${name}` : ''}!`,
      body: 'This is your AI Receptionist: an agent that answers calls, makes job calls and chats with your website visitors. Take a one-minute tour of where everything is.',
    },
    { target: 'nav-dashboard', placement: 'right', title: 'Dashboard', body: 'A live overview: calls and chats today, what is happening right now, and whether every part of the system is working.' },
    { target: 'nav-analytics', placement: 'right', title: 'Analytics', body: 'Trends over time, how calls ended, the job-call funnel, and the full call log you can export as CSV.' },
    { target: 'nav-webchat', placement: 'right', title: 'Chat', body: 'Website conversations grouped by visitor email, a test chat with your agent, and the widget code for your site. A green dot here means unread messages.' },
    { target: 'nav-realcall', placement: 'right', title: 'Make Outbound Call', body: 'Dial any number and the AI agent places the call over your SIP line, or test it in the browser with your microphone.' },
    { target: 'nav-inbound', placement: 'right', title: 'Inbound Calls', body: 'Every call the agent answered on your inbound line, with recordings, transcripts and a timeline.' },
    { target: 'nav-jobcalls', placement: 'right', title: 'Outbound Job Calls', body: 'Load contacts from your CRM or a CSV, and the agent calls each one about a matching job.' },
    {
      target: ['nav-followups', 'nav-dnc', 'nav-notinterested', 'nav-hungup'], placement: 'right', title: 'Call outcomes',
      body: 'The agent sorts people as it talks to them: follow-up requests, people who asked never to be called, people not interested, and calls that were hung up.',
    },
    { target: 'nav-settings', placement: 'right', icon: 'fa-flag-checkered', title: 'Start here: Settings', body: 'Give the agent its name, voice and script, connect your SIP/VoIP account, and set call rules. Most new users begin here.' },
    { target: 'agent-status', placement: 'bottom', title: 'Agent status', body: 'Shows the agent is online and ready to take calls and chats.' },
    { target: 'tour-help', placement: 'bottom', title: 'Help is always here', body: 'Click this on any page to replay its tour or this welcome tour, or to turn automatic tours on and off.' },
    { target: 'download-db', placement: 'right', title: 'Back up your data', body: 'Downloads the whole database as one compressed file. Do this regularly.' },
    { target: 'account-menu', placement: 'bottom', title: 'Your account', body: 'Your sign-in details and signing out.' },
    {
      icon: 'fa-circle-check',
      title: 'You are all set',
      body: 'Each page shows a short tour the first time you open it. You can skip any tour, and replay it from the ? button.',
    },
  ],
});

/** One short tour per page, shown the first time the page is opened. */
export const pageTours: Record<string, Tour> = {
  dashboard: {
    id: 'dashboard', label: 'Dashboard tour',
    steps: [
      { target: 'system-status', title: 'System status', body: 'Live health of each part: backend, database, AI model, SIP line and more. Expand it to see details when something is not green.' },
      { target: 'dash-period', title: 'Pick a period', body: 'Switch between today, 7 days, 30 days or all time. The page refreshes by itself every 30 seconds.' },
      { target: 'dash-stats', title: 'Key numbers', body: 'Calls, chats and outcomes for the period you picked.' },
      { target: 'dash-activity', title: 'Activity', body: 'Calls and chats over time. Hover a bar for the exact numbers, or switch to a table.' },
      { target: 'dash-now', title: 'Right now', body: 'Calls in progress and what is waiting in the queue at this moment.' },
      { target: 'dash-recent', title: 'Recent activity', body: 'The latest calls and chats as they happen.' },
      { target: 'dash-diagnostic', title: 'Diagnostic tool', body: 'If something is not working, run a check here to find out which part needs attention.' },
    ],
  },
  analytics: {
    id: 'analytics', label: 'Analytics tour',
    steps: [
      { target: 'an-period', title: 'Period', body: 'Choose the time range. Arrows on the numbers compare with the previous period.' },
      { target: 'an-export', title: 'Export', body: 'Download every call in this period as a CSV file for Excel or your CRM.' },
      { target: 'an-summary', title: 'Summary', body: 'Total calls, answer rate, average duration and other headline numbers.' },
      { target: 'an-trend', title: 'Trends and outcomes', body: 'Calls over time, how they ended, when they happen, and the job-call funnel.' },
      { target: 'an-log', title: 'Call log', body: 'Every call with its result. Search and filter to find a specific one.' },
    ],
  },
  webchat: {
    id: 'webchat', label: 'Chat tour',
    steps: [
      { target: 'chat-tabs', title: 'Three tabs', body: 'Website conversations from real visitors, a Test chat to try your agent, and Widget setup to put the chat on your website.' },
      { target: 'chat-visitors', placement: 'right', title: 'Visitors', body: 'Each visitor by email, newest first. Unread messages show a count. Use the search box to find someone.' },
      { target: 'chat-thread', placement: 'left', title: 'Conversation', body: 'Pick a visitor to read what they and the agent said, and which pages they were on.' },
    ],
  },
  realcall: {
    id: 'realcall', label: 'Make Outbound Call tour',
    steps: [
      { target: 'call-dialpad', placement: 'right', title: 'Dial pad', body: 'Type a number (and optionally a name) and press call: the AI agent places a real call over your SIP line. The badge at the top shows whether the line is ready.' },
      { target: 'call-browser', placement: 'top', title: 'Test in your browser', body: 'Talk to the agent yourself through your microphone, without making a phone call. Works in Chrome or Edge.' },
      { target: 'call-side', placement: 'left', title: 'Live call and history', body: 'While a call runs you see the live transcript here, and your recent calls below.' },
    ],
  },
  inbound: {
    id: 'inbound', label: 'Inbound Calls tour',
    steps: [
      { target: 'in-totals', title: 'Totals', body: 'How many calls came in and how they ended.' },
      { target: 'in-filters', title: 'Search and filter', body: 'Find a caller by number, name or anything that was said. Filter by status and date, and export to CSV.' },
      { target: 'in-list', placement: 'right', title: 'Calls', body: 'Every answered call. Click one to open it.' },
      { target: 'in-details', placement: 'left', title: 'Call details', body: 'Play the recording, read the transcript and see the timeline of the call.' },
    ],
  },
  jobcalls: {
    id: 'jobcalls', label: 'Outbound Job Calls tour',
    steps: [
      { target: 'job-status', title: 'Calling status', body: 'Whether VoIP is ready and if calling is automatic or manual. "Call all queued" starts calling everyone waiting.' },
      { target: 'job-crm', placement: 'right', title: 'Contacts from your CRM', body: 'Fetch contacts and their matching jobs straight from your CRM.' },
      { target: 'job-csv', placement: 'left', title: 'Or upload a CSV', body: 'Download the template, fill one row per contact with the job to offer, and upload it.' },
      { target: 'job-calls', placement: 'top', title: 'Contacts and calls', body: 'Each contact with their call status and result. Call someone now, or open a call to see what was said.' },
    ],
  },
  followups: {
    id: 'followups', label: 'Follow-ups tour',
    steps: [
      { target: 'list-intro', title: 'Follow-ups', body: 'Callback and meeting requests from chats and calls. Callbacks are redialled by the agent at the time asked for; meetings are for your team to arrange.' },
      { target: 'list-filters', title: 'Find and filter', body: 'Search, and switch between meetings and callbacks.' },
    ],
  },
  dnc: {
    id: 'dnc', label: 'Do Not Call tour',
    steps: [
      { target: 'list-stats', title: 'The Do Not Call list', body: 'Numbers the agent will never call. They are added automatically when someone asks on a call.' },
      { target: 'dnc-add', title: 'Add a number', body: 'Add a number yourself when someone asks by email or phone.' },
      { target: 'list-root', placement: 'top', title: 'The list', body: 'Search the list or remove a number that was added by mistake.' },
    ],
  },
  notinterested: {
    id: 'notinterested', label: 'Not Interested tour',
    steps: [
      { target: 'list-intro', title: 'Not interested', body: 'People who turned a role down. They are held for the days set in Call Rules, then may be called about other roles.' },
      { target: 'list-filters', title: 'Find and filter', body: 'Search, see who is still on hold, and export the list.' },
    ],
  },
  hungup: {
    id: 'hungup', label: 'Hung Up tour',
    steps: [
      { target: 'list-stats', title: 'Hung-up calls', body: 'Calls where the person put the phone down before the agent finished.' },
      { target: 'list-root', placement: 'top', title: 'The calls', body: 'Click a row to see the last thing each side said. The number waits for the Call Rules time before it is called again.' },
    ],
  },
  settings: {
    id: 'settings', label: 'Settings tour',
    steps: [
      { target: 'set-groups', title: 'Settings groups', body: 'System (company, language and AI model), Agent (voice, outbound agents, scripts and knowledge), Calling (your SIP account, inbound and outbound calling), Webhooks and GuardRails (call rules).' },
      { target: 'set-tabs', title: 'Tabs', body: 'Each group has its own tabs. The page remembers the last one you opened.' },
      { target: 'set-save', placement: 'left', title: 'How it saves', body: 'This note tells you how the current group is saved: some save with a button, some as you type.' },
      { target: 'set-content', placement: 'top', title: 'Recommended first steps', body: '1. System › General: company name and language.  2. Agent › Agents Setup: the names your agents use.  3. Agent › Voice: the voice.  4. Agent › Behavior & Scripts.  5. Calling › SIP / VoIP Account to make and take real calls.' },
    ],
  },
};
