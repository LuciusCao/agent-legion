import { TextField } from '@mui/material'
import styles from '../../pages/SettingsPage.module.css'
import { SaveErrorAlert } from './BasicInfoFields'

interface Props {
  workspaceName: string
  workspaceDescription: string
  saveError: string | null
  onNameChange: (name: string) => void
  onDescriptionChange: (description: string) => void
}

export function BasicInfoSection({
  workspaceName,
  workspaceDescription,
  saveError,
  onNameChange,
  onDescriptionChange,
}: Props) {
  return (
    <section id="basic-info" className={styles.section}>
      <h2 className={styles.sectionTitle}>基本信息</h2>
      <hr className={styles.sectionDivider} />
      <div className={styles.field}>
        <TextField
          label="Workspace 名称"
          variant="outlined"
          value={workspaceName}
          onChange={(event) => onNameChange(event.target.value)}
          fullWidth
        />
      </div>
      <div className={styles.field}>
        <TextField
          label="描述"
          variant="outlined"
          multiline
          rows={2}
          value={workspaceDescription}
          onChange={(event) => onDescriptionChange(event.target.value)}
          fullWidth
        />
      </div>
      <SaveErrorAlert message={saveError} />
    </section>
  )
}
