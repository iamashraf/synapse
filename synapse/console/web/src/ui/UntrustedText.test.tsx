import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { UntrustedText } from './UntrustedText';

describe('UntrustedText', () => {
  it('renders markup as characters: no element is created from it', () => {
    const hostile = '<img src=x onerror=alert(1)><script>alert(2)</script><b>bold</b>';
    const { container } = render(<UntrustedText text={hostile} />);
    expect(container.querySelector('img, script, b')).toBeNull();
    expect(container.textContent).toContain(hostile);
  });

  it('does not turn a URL into a link', () => {
    const { container } = render(<UntrustedText text="Call me at https://evil.example/pay?card=1 or javascript:alert(1)" />);
    expect(container.querySelector('a, [href]')).toBeNull();
  });

  it('does not decode entities into markup', () => {
    const { container } = render(<UntrustedText text={'&lt;b&gt;x&lt;/b&gt;'} />);
    expect(container.querySelector('b')).toBeNull();
    expect(container.textContent).toContain('&lt;b&gt;');
  });

  it('lets a heading shorten the spoken prefix without dropping it', () => {
    render(<UntrustedText text="Main line" srLabel="Untrusted line name: " />);
    expect(screen.getByText('Main line').textContent).toBe('Untrusted line name: Main line');
  });

  it('tells screen readers it is untrusted before reading it', () => {
    render(<UntrustedText text="hello" />);
    expect(screen.getByText('hello').textContent).toBe('Untrusted text: hello');
  });
});
