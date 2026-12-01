import { useMemo, useState } from 'react'
import {
  Button,
  Checkbox,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControlLabel,
  TextField,
  Typography,
} from '@mui/material'
import type { WorkflowNodeRecord } from '../../types'
import { MaterialIcon } from '../MaterialIcon'
import { normalizeArtifactNames } from './releaseManifestModel'
import styles from './ReleaseManifestSection.module.css'

interface Props {
  nodes: WorkflowNodeRecord[]
  existingNames: string[]
  onClose: () => void
  onAdd: (names: string[]) => void
}

export function ReleaseManifestAddDialog({
  nodes,
  existingNames,
  onClose,
  onAdd,
}: Props) {
  const [selectedNodeKey, setSelectedNodeKey] = useState(
    () =>
      nodes.find((node) =>
        (node.outputs ?? []).some((name) => !existingNames.includes(name))
      )?.key ??
      nodes[0]?.key ??
      ''
  )
  const [selectedNames, setSelectedNames] = useState<string[]>([])
  const [customName, setCustomName] = useState('')
  const existing = useMemo(() => new Set(existingNames), [existingNames])
  const selectedNode =
    nodes.find((node) => node.key === selectedNodeKey) ??
    nodes.find((node) =>
      (node.outputs ?? []).some((name) => !existing.has(name))
    ) ??
    nodes[0]
  const additions = normalizeArtifactNames(
    [...selectedNames, customName.trim()].filter(Boolean)
  ).filter((name) => !existing.has(name))

  function toggleName(name: string, checked: boolean) {
    setSelectedNames((current) =>
      checked
        ? normalizeArtifactNames([...current, name])
        : current.filter((item) => item !== name)
    )
  }

  return (
    <Dialog
      open
      onClose={onClose}
      fullWidth
      maxWidth="sm"
      aria-labelledby="release-manifest-add-title"
    >
      <DialogTitle id="release-manifest-add-title">新增发布输出</DialogTitle>
      <DialogContent>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          按节点选择 artifacts，可多选；同一节点可加入一个或多个。
        </Typography>
        {nodes.length > 0 ? (
          <>
            <TextField
              select
              label="节点"
              value={selectedNode?.key ?? ''}
              onChange={(event) => setSelectedNodeKey(event.target.value)}
              SelectProps={{ native: true }}
              fullWidth
              size="small"
              sx={{ mb: 2 }}
            >
              {nodes.map((node) => (
                <option key={node.key} value={node.key}>
                  {node.label || node.key}（{node.key}）·{' '}
                  {(node.outputs ?? []).length} 个 artifacts
                </option>
              ))}
            </TextField>
            <div className={styles.pickerLabel}>选择 Artifacts</div>
            {(selectedNode?.outputs ?? []).length === 0 ? (
              <p className={styles.pickerEmpty}>此节点没有声明 artifacts。</p>
            ) : (
              <div className={styles.artifactPicker}>
                {normalizeArtifactNames(selectedNode?.outputs ?? []).map(
                  (name) => {
                    const alreadyAdded = existing.has(name)
                    return (
                      <FormControlLabel
                        key={name}
                        className={styles.artifactOption}
                        control={
                          <Checkbox
                            size="small"
                            checked={selectedNames.includes(name)}
                            disabled={alreadyAdded}
                            onChange={(event) =>
                              toggleName(name, event.target.checked)
                            }
                            inputProps={{
                              'aria-label': `选择 artifact ${name}`,
                            }}
                          />
                        }
                        label={
                          <span className={styles.optionLabel}>
                            <code>{name}</code>
                            {alreadyAdded && (
                              <span className={styles.chip}>已加入</span>
                            )}
                          </span>
                        }
                      />
                    )
                  }
                )}
              </div>
            )}
          </>
        ) : (
          <p className={styles.pickerEmpty}>当前工作流尚未加载节点信息。</p>
        )}
        <TextField
          label="其他 artifact 名称（可选）"
          value={customName}
          onChange={(event) => setCustomName(event.target.value)}
          helperText="也可加入当前工作流未声明的通用 artifact 名称。"
          fullWidth
          size="small"
          sx={{ mt: 2 }}
          inputProps={{ 'aria-label': '其他 artifact 名称' }}
        />
      </DialogContent>
      <DialogActions>
        <Button variant="text" onClick={onClose}>
          取消
        </Button>
        <Button
          variant="contained"
          startIcon={<MaterialIcon name="add" />}
          disabled={additions.length === 0}
          onClick={() => onAdd(additions)}
        >
          加入清单{additions.length > 0 ? `（${additions.length}）` : ''}
        </Button>
      </DialogActions>
    </Dialog>
  )
}
