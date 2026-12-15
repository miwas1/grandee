// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { EditableCell } from './ui'
import { nextItemCode } from '../lib/bill'
import { handled } from '../lib/async'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  container = document.createElement('div')
  document.body.appendChild(container)
  root = createRoot(container)
})

afterEach(() => {
  act(() => root.unmount())
  container.remove()
})

function render(element: React.ReactElement) {
  act(() => root.render(element))
}

function type(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set
  act(() => {
    setter?.call(input, value)
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

function key(input: HTMLInputElement, name: string) {
  act(() => {
    input.dispatchEvent(new KeyboardEvent('keydown', { key: name, bubbles: true, cancelable: true }))
  })
}

async function flush() {
  await act(async () => {
    await Promise.resolve()
    await Promise.resolve()
  })
}

describe('EditableCell', () => {
  it('reverts to the saved value when the server rejects the edit', async () => {
    const onCommit = vi.fn(() => Promise.reject(new Error('Rate must be a number.')))
    render(createElement(EditableCell, { value: '85000.00', onCommit, ariaLabel: 'Rate' }))
    const input = container.querySelector('input') as HTMLInputElement
    type(input, 'abc')
    key(input, 'Enter')
    expect(onCommit).toHaveBeenCalledWith('abc')
    await flush()
    expect(input.value).toBe('85000.00')
  })

  it('keeps the edit when the save succeeds', async () => {
    const onCommit = vi.fn(() => Promise.resolve())
    render(createElement(EditableCell, { value: 'Door', onCommit, ariaLabel: 'Description' }))
    const input = container.querySelector('input') as HTMLInputElement
    type(input, 'Single door')
    key(input, 'Enter')
    await flush()
    expect(input.value).toBe('Single door')
  })

  it('does not save a blank required value and restores the previous one', () => {
    const onCommit = vi.fn()
    render(createElement(EditableCell, { value: 'No.', onCommit, ariaLabel: 'Unit', required: true }))
    const input = container.querySelector('input') as HTMLInputElement
    type(input, '   ')
    key(input, 'Enter')
    expect(onCommit).not.toHaveBeenCalled()
    expect(input.value).toBe('No.')
  })

  it('escape cancels the edit without saving, even though it blurs a focused input', () => {
    const onCommit = vi.fn()
    render(createElement(EditableCell, { value: 'A101', onCommit, ariaLabel: 'Sheet' }))
    const input = container.querySelector('input') as HTMLInputElement
    act(() => input.focus())
    type(input, 'WRONG')
    key(input, 'Escape')
    expect(document.activeElement).not.toBe(input)
    expect(onCommit).not.toHaveBeenCalled()
    expect(input.value).toBe('A101')
    // A later genuine edit still saves.
    act(() => input.focus())
    type(input, 'A102')
    act(() => input.blur())
    expect(onCommit).toHaveBeenCalledWith('A102')
  })

  it('blur saves an edit once', () => {
    const onCommit = vi.fn()
    render(createElement(EditableCell, { value: 'x', onCommit, ariaLabel: 'Cell' }))
    const input = container.querySelector('input') as HTMLInputElement
    act(() => input.focus())
    type(input, 'y')
    key(input, 'Enter')
    act(() => input.blur())
    expect(onCommit).toHaveBeenCalledTimes(1)
  })

  it('arrow keys commit and move to the same column in the next row', () => {
    const commits: string[] = []
    render(
      createElement(
        'div',
        { 'data-grid-scope': true },
        ['1', '2', '3'].map((row) =>
          createElement(EditableCell, {
            key: row,
            value: `rate ${row}`,
            onCommit: (value: string) => commits.push(`${row}:${value}`),
            ariaLabel: `Rate ${row}`,
            gridColumn: 'rate',
          }),
        ),
      ),
    )
    const inputs = Array.from(container.querySelectorAll('input'))
    act(() => inputs[0].focus())
    type(inputs[0], '100')
    key(inputs[0], 'ArrowDown')
    expect(commits).toEqual(['1:100'])
    expect(document.activeElement).toBe(inputs[1])
    key(inputs[1], 'ArrowUp')
    expect(document.activeElement).toBe(inputs[0])
    key(inputs[0], 'ArrowUp')
    expect(document.activeElement).toBe(inputs[0])
  })

  it('takes focus when mounted with autoFocus (new bill row) and reports it once', () => {
    const onAutoFocused = vi.fn()
    render(
      createElement(EditableCell, {
        value: '',
        onCommit: vi.fn(),
        ariaLabel: 'Description',
        autoFocus: true,
        onAutoFocused,
      }),
    )
    expect(document.activeElement).toBe(container.querySelector('input'))
    expect(onAutoFocused).toHaveBeenCalledTimes(1)
  })

  it('associates with an external label through id', () => {
    render(createElement(EditableCell, { id: 'label-x', value: 'D01-1', onCommit: vi.fn(), ariaLabel: 'Label' }))
    expect(container.querySelector('#label-x')).not.toBeNull()
  })
})

describe('bill helpers', () => {
  it('never proposes an item number that already exists', () => {
    const items = [{ code: '1.1' }, { code: '1.3' }] as { code: string }[]
    expect(nextItemCode({ code: '1', items } as never)).toBe('1.4')
    expect(nextItemCode({ code: '', items: [] } as never)).toBe('1.1')
    expect(nextItemCode({ code: '2', items: [{ code: 'custom' }, { code: 'x' }] } as never)).toBe('2.3')
  })

  it('handled() keeps the rejection for callers without an unhandled warning', async () => {
    const promise = handled(Promise.reject(new Error('no')))
    await expect(promise).rejects.toThrow('no')
  })
})
