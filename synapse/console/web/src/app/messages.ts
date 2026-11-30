/** Strings of the app shell and its route guard. */
export const messages = {
  notBuilt: 'This page is not built yet',
  notBuiltNote: 'It is planned. Use the other pages in the navigation for now.',
  noDesign: 'No design yet',
  noDesignNote: 'The specs do not describe this screen. It is listed under "to decide".',
  /** The sentence for a page that exists but is not one of this person's views. */
  notYourView: "This page is not part of your role's views.",
  switchAccount: 'Switch account',
  signOut: 'Sign out',
  yourRoles: 'Your roles',
  yourRolesNote: 'One sign-in and one combined view. You never switch roles.',
  roleLabels: { admin: 'Admin', flow_designer: 'Flow designer', supervisor: 'Supervisor', agent: 'Agent', superuser: 'Superuser' },
  roleAdds: {
    admin: 'Set up flows, specialist agents, tools, policies and phone numbers. Manage supervisors and agents.',
    supervisor: 'Monitor live calls, the queue and alerts. Listen to any call. Whisper and join calls with a person. Take over a call from the person on it. Manage your team.',
    flow_designer: 'Build, test and publish workflows, flows, tools and phone number bindings. No people or calls.',
    agent: 'Take calls on your desk and see your own call history.',
    superuser: 'Manage administrators and people. Read the audit log.',
  },
  /** Sections come first in this order; any other group follows in the order the server sent. */
  navSections: ['My work', 'Monitor', 'Set up', 'People'],
} as const;
