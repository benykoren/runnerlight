{{- define "runhold.name" -}}
{{- if contains "runhold" .Release.Name }}{{ .Release.Name | trunc 50 | trimSuffix "-" }}{{ else }}{{ printf "%s-runhold" (.Release.Name | trunc 42 | trimSuffix "-") }}{{ end -}}
{{- end }}

{{- define "runhold.select" -}}
app.kubernetes.io/name: runhold
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "runhold.labels" -}}
{{ include "runhold.select" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end }}

{{- define "runhold.secret" -}}
{{ .Values.existingSecret | default (include "runhold.name" .) }}
{{- end }}

{{- /* The chart's own values first; [settings] may add to them and change them. */}}
{{- define "runhold.ini" -}}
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
