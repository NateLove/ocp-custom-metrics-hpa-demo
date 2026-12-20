{{/* The app image: repository (default: the release namespace's ImageStream in
     the internal registry) by digest if set, else by tag. */}}
{{- define "hpa-demo.image" -}}
{{- $repo := .Values.image.repository | default (printf "image-registry.openshift-image-registry.svc:5000/%s/latency-api" .Release.Namespace) -}}
{{- if .Values.image.digest -}}
{{ $repo }}@{{ .Values.image.digest }}
{{- else -}}
{{ $repo }}:{{ .Values.image.tag }}
{{- end -}}
{{- end }}

{{/* metadata.annotations for a Deployment: the image trigger, if enabled.
     Call with (dict "root" $ "container" "<container name>"). */}}
{{- define "hpa-demo.deploymentAnnotations" -}}
{{- $t := .root.Values.imageTrigger -}}
{{- if $t.enabled }}
annotations:
  # Redeploy automatically when a new image lands in the ImageStreamTag
  image.openshift.io/triggers: '[{"from":{"kind":"ImageStreamTag","name":"{{ $t.imageStreamTag }}"{{ with $t.namespace }},"namespace":"{{ . }}"{{ end }}},"fieldPath":"spec.template.spec.containers[?(@.name==\"{{ .container }}\")].image"}]'
{{- end }}
{{- end }}
