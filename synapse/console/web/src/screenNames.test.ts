// At the root (spec 6.2 lets root tests import any layer): CSS guards for names that must stay readable at 1280 by 720.
// A table cell wraps anywhere by default (ui/Table.css); an id such as lost_card_line must not break mid-word.
import { expect, it } from 'vitest';
import flowsCss from '@/features/flows/FlowsScreen.css?raw';
import linesCss from '@/features/lines/LinesScreen.css?raw';
import inspectorCss from '@/features/flows/editor/Inspector.css?raw';
import shellCss from '@/app/AppShell.css?raw';

it('a flow name in the Flows list never breaks mid-word, and a description word breaks only when it is longer than the column', () => {
  expect(flowsCss).toMatch(/\.flows-toggle\s*\{[^}]*white-space:\s*nowrap/);
  expect(flowsCss).toMatch(/\.flows-clamp \.untrusted\s*\{[^}]*overflow-wrap:\s*break-word/);
});

it('the flow a phone number runs breaks only between the name and the version', () => {
  expect(linesCss).toMatch(/\.lines-runs\s*\{[^}]*overflow-wrap:\s*normal/);
});

it('an outcome row gives its event select the whole first line; the raw key and Delete share the second', () => {
  expect(inspectorCss).toMatch(/\.flows-conn-top\s*\{[^}]*flex-wrap:\s*wrap/);
  expect(inspectorCss).toMatch(/\.flows-conn-top \.in\s*\{[^}]*flex:\s*1 1 100%/);
  expect(inspectorCss).toMatch(/\.flows-conn-top \.btn\s*\{[^}]*order:\s*2/);
});

it('the breadcrumb at phone width takes its own width, so the top bar wraps its end onto a new row instead of cutting the trail to a letter', () => {
  const phone = /@media \(max-width: 767\.98px\) \{([\s\S]*?)\n\}/.exec(shellCss)?.[1] ?? '';
  expect(phone).toMatch(/\.crumb\s*\{[^}]*flex:\s*1 1 auto/);
  expect(shellCss).toMatch(/\.crumb\s*\{[^}]*min-width:\s*0;[^}]*white-space:\s*nowrap;[^}]*text-overflow:\s*ellipsis/); // a trail still too long ends in an ellipsis on the current crumb
});
