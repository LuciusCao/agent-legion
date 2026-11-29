import { describe, expect, it } from 'vitest'
import { parseRunExpansionDeclaration } from './runExpansionDefinition'

describe('parseRunExpansionDeclaration', () => {
  it('reads the generic start declaration without interpreting business fields', () => {
    const yaml = `
key: target
nodes:
  start:
    type: start
    accepted_item_types: [material]
    run_expansion:
      node: prepare
      artifact: run_items.json
  prepare:
    type: code
    config_schema:
      properties:
        variant_count: {type: integer, default: 3}
`
    expect(parseRunExpansionDeclaration(yaml)).toEqual({
      node: 'prepare',
      artifact: 'run_items.json',
    })
  })

  it('supports the legacy text_input carrier and rejects ordinary or malformed definitions', () => {
    expect(
      parseRunExpansionDeclaration(`
nodes:
  start:
    type: start
    text_input:
      run_expansion: {node: prepare, artifact: items.json}
`)
    ).toEqual({ node: 'prepare', artifact: 'items.json' })
    expect(parseRunExpansionDeclaration('nodes: {}')).toBeNull()
    expect(parseRunExpansionDeclaration('nodes: [')).toBeNull()
    expect(
      parseRunExpansionDeclaration(`
nodes:
  start:
    type: start
    run_expansion: {node: '', artifact: items.json}
`)
    ).toBeNull()
  })
})
