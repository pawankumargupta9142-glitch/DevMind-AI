import { Check, CircleOff, Settings2 } from 'lucide-react'
import PageHeader from '../components/PageHeader'
import StatusBanner from '../components/StatusBanner'
import { apiConfiguration } from '../services/api'

export default function SettingsPage() {
  const apiUrl = apiConfiguration.baseUrl

  return (
    <>
      <PageHeader
        description="Review the current frontend setup. Account and workspace settings will be available after backend integration."
        eyebrow="Preferences"
        title="Settings"
      />
      <StatusBanner>
        <strong>Local UI configuration only.</strong> These values do not update a server or change account settings.
      </StatusBanner>
      <section aria-labelledby="configuration-title" className="panel" style={{ marginTop: 20 }}>
        <div className="panel-heading">
          <div>
            <h2 id="configuration-title">Frontend configuration</h2>
            <p>Environment values visible to this Vite application.</p>
          </div>
          <Settings2 aria-hidden="true" color="#858fa4" size={16} />
        </div>
        <div className="panel-content">
          <div className="settings-list">
            <div className="settings-row">
              <div>
                <strong>API base URL</strong>
                <p>Reserved for future API integration. No requests are currently sent.</p>
              </div>
              <span className="settings-value">{apiUrl || 'Not configured'}</span>
            </div>
            <div className="settings-row">
              <div>
                <strong>API integration</strong>
                <p>The frontend currently uses no backend endpoints.</p>
              </div>
              <span className="settings-value status-value">
                <CircleOff aria-hidden="true" size={12} /> Not connected
              </span>
            </div>
            <div className="settings-row">
              <div>
                <strong>Environment example</strong>
                <p>Copy <code>.env.example</code> to <code>.env</code> for local configuration.</p>
              </div>
              <span className="settings-value status-value">
                <Check aria-hidden="true" size={12} /> Safe placeholder only
              </span>
            </div>
          </div>
        </div>
      </section>
    </>
  )
}
