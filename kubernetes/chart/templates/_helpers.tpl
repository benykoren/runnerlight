{{- define "runnerlight.name" -}}
{{- if contains "runnerlight" .Release.Name }}{{ .Release.Name | trunc 50 | trimSuffix "-" }}{{ else }}{{ printf "%s-runnerlight" (.Release.Name | trunc 42 | trimSuffix "-") }}{{ end -}}
{{- end }}

{{- define "runnerlight.select" -}}
app.kubernetes.io/name: runnerlight
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "runnerlight.labels" -}}
{{ include "runnerlight.select" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end }}

{{- define "runnerlight.secret" -}}
{{ .Values.existingSecret | default (include "runnerlight.name" .) }}
{{- end }}

{{- /* The chart's own values first; [settings] may add to them and change them. */}}
{{- define "runnerlight.ini" -}}
{{- $sections := dict
  "gitlab" (dict "url" (required "gitlab.url is needed: the address of your GitLab" .Values.gitlab.url) "token_file" "/secrets/gitlab-token" "groups" .Values.gitlab.groups "projects" .Values.gitlab.projects)
  "runner" (dict "metrics_urls" (join ", " .Values.runner.metricsUrls))
  "kubernetes" (dict "namespaces" (join ", " .Values.runner.jobNamespaces))
  "web" (dict "listen" "0.0.0.0:8080" "password_text_file" "/secrets/password" "metrics" (ternary "yes" "no" .Values.metrics.enabled))
  "licence" (dict "file" "/secrets/licence")
  "storage" (dict "data_dir" "/data") }}
{{- range $section, $settings := mergeOverwrite $sections (deepCopy .Values.settings) }}
[{{ $section }}]
{{- range $key, $value := $settings }}
{{ $key }} = {{ $value }}
{{- end }}
{{ end }}
{{- end }}
