import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { Link, ParamsProvider, RouterProvider, href, matchPath, useParams, useRouter } from './router';

describe('matchPath', () => {
  it('matches a pattern and returns decoded params', () => {
    expect(matchPath('/desk/call/:cid', '/desk/call/3f9a')).toEqual({ cid: '3f9a' });
    expect(matchPath('/knowledge/answers/:aid', '/knowledge/answers/a%2Fb')).toEqual({ aid: 'a/b' });
  });

  it('treats a malformed %-escape as no match instead of throwing', () => {
    expect(matchPath('/desk/call/:cid', '/desk/call/%E0')).toBeNull();
  });

  it('does not match a different length or literal', () => {
    expect(matchPath('/desk', '/desk/call/1')).toBeNull();
    expect(matchPath('/desk/call/:cid', '/desk/wrapup/1')).toBeNull();
    expect(matchPath('/wall', '/')).toBeNull();
  });
});

describe('href', () => {
  it('fills and encodes params', () => {
    expect(href('/desk/call/:cid', { cid: 'a b' })).toBe('/desk/call/a%20b');
  });
});

function Where() {
  const { path } = useRouter();
  return <p>at {path}</p>;
}

describe('RouterProvider, Link and useParams', () => {
  it('navigates with the History API and marks the current link', async () => {
    window.history.replaceState(null, '', '/wall');
    render(
      <RouterProvider>
        <Link to="/wall">Wall</Link>
        <Link to="/team">Team</Link>
        <Where />
      </RouterProvider>,
    );
    expect(screen.getByRole('link', { name: 'Wall' }).getAttribute('aria-current')).toBe('page');
    await userEvent.click(screen.getByRole('link', { name: 'Team' }));
    expect(window.location.pathname).toBe('/team');
    expect(screen.getByText('at /team')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Team' }).getAttribute('aria-current')).toBe('page');
  });

  it('follows the back button', async () => {
    window.history.replaceState(null, '', '/wall');
    render(
      <RouterProvider>
        <Link to="/team">Team</Link>
        <Where />
      </RouterProvider>,
    );
    await userEvent.click(screen.getByRole('link', { name: 'Team' }));
    window.history.back();
    await screen.findByText('at /wall');
  });

  it('reads params for the route it was registered under, and refuses another pattern', () => {
    function Screen() {
      const { cid } = useParams('/desk/call/:cid');
      return <p>call {cid}</p>;
    }
    const { rerender } = render(
      <ParamsProvider pattern="/desk/call/:cid" params={{ cid: '3f9a' }}>
        <Screen />
      </ParamsProvider>,
    );
    expect(screen.getByText('call 3f9a')).toBeTruthy();
    expect(() => {
      rerender(
        <ParamsProvider pattern="/wall/:cid" params={{ cid: '1' }}>
          <Screen />
        </ParamsProvider>,
      );
    }).toThrow(/outside that route/);
  });
});
