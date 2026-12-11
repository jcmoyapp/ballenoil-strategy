name: Captura de Precios

on:
  schedule:
    - cron: '*/5 * * * *'   # cada 5 minutos
  workflow_dispatch:  # permite lanzarlo manualmente desde GitHub

jobs:
  capture:
    runs-on: ubuntu-latest
    permissions:
      contents: write

    steps:
      - name: Checkout repo
        uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683  # v4.2.2 (fijado por SHA)

      # DIAGNÓSTICO TEMPORAL (2026-12-11): comprobar si el bloqueo es específico de Python
      # o de la red/IP en general — si curl TAMBIÉN falla, confirma que es la red; si curl
      # SÍ conecta, el problema es más concreto y se puede arreglar en el script. Quitar
      # este paso una vez tengamos la respuesta.
      - name: Diagnóstico de red (curl)
        continue-on-error: true
        run: |
          echo "Probando conexión directa con curl..."
          curl -v --max-time 30 -o /dev/null -w "\nHTTP %{http_code} — tiempo total %{time_total}s\n" \
            "https://energia.serviciosmin.gob.es/ServiciosRESTCarburantes/PreciosCarburantes/EstacionesTerrestres/" \
            || echo "CURL FALLÓ (sin respuesta o error de conexión)"

      - name: Capturar precios del Ministerio
        run: python3 .github/scripts/capture_prices.py

      - name: Guardar cambios
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "github-actions[bot]@users.noreply.github.com"
          git add data/historico_precios.json data/estaciones_snapshot.json data/estaciones_eventos.json
          git diff --staged --quiet || git commit -m "snapshot: $(date -u +'%Y-%m-%d %H:%M UTC')"
          git push
