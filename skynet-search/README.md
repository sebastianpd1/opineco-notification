# Integración elegida para Skynet

Usar el [puente de Personal Digital](https://github.com/sebastianpd1/personal-digital/pull/1) y el cambio en normalizador/web.py. Configurar SKYNET_SEARCH_URL=https://nucleo-api-production-f83e1458.up.railway.app/search y SKYNET_SEARCH_TOKEN exclusivo del normalizador una vez validado el núcleo. El cliente agrega /v1/jobs. El token del puente nunca se entrega a la aplicación.

El servidor, la base SQLite y el worker independiente que se describen abajo son un prototipo alternativo. No desplegarlos junto al puente.

# Skynet Search

Un servicio independiente para backends y agentes de Skynet. El Mac Pro solo inicia conexiones salientes. No se exponen puertos en Linux y no se modifica inventario.

## Railway

Crear un servicio separado del hub, raíz /skynet-search, Dockerfile incluido, una réplica, volumen persistente en /data y dominio HTTPS. Comprobar GET /health (solo servidor, no disponibilidad de Linux). Configurar WORKER_TOKEN y APP_TOKENS, este último como objeto JSON con una clave por integración, por ejemplo {"normalizador":"...","ultra":"...","agente":"..."}. Sustituir cada valor y el token del worker por secretos diferentes generados con openssl rand -hex 32. No incluir secretos en el repositorio, navegador o prompts.

## Linux

Usar un usuario dedicado y checkout en ~/opineco-notification. Crear entorno con python3 -m venv ~/opineco-notification/normalizador/.venv. Guardar en ~/.config/skynet-search.env (modo 600) una variable por línea con SEARCH_URL (origen HTTPS de Railway sin ruta), WORKER_TOKEN y SEARCH_MODE.

- shared para varias personas. Agregar SERPAPI_KEY, ANTHROPIC_API_KEY y CLAUDE_MODEL. Búsquedas por API de Google de SerpApi y verificación por Anthropic. Tiene costo. No enviar datos personales ni secretos. Este modo no requiere escritorio.
- personal para un único operador. Usar una instancia separada con solo sus clientes autorizados. Instalar Chrome, Playwright en el entorno y Claude CLI con sesión personal en el PATH del servicio. Desde normalizador ejecutar .venv/bin/python norma.py chrome para preparar el perfil. Configurar DISPLAY y XAUTHORITY de la sesión gráfica. Mantener la sesión abierta. Chrome usa el perfil y la caché local de norma.py, que persiste sin vencimiento. Si Google solicita verificación, resolverla en ese escritorio. El reinicio de Linux requiere recuperar esa sesión antes de buscar.

Desde skynet-search, con el archivo privado preparado:

    mkdir -p ~/.config/systemd/user
    cp skynet-search.service ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user enable --now skynet-search.service
    journalctl --user -u skynet-search.service -n 30

Para shared, habilitar persistencia del gestor de usuario al arrancar con loginctl enable-linger para la cuenta del servicio. Ejecutar un solo worker por perfil. Consulta cada 3 s, renueva cada 25 s y pierde la reserva a los 90 s. Hasta tres tomas por pérdida de conexión, con posible repetición de consultas externas. Los errores explícitos son terminales. La espera en cola vence a la hora y los resultados se purgan 24 h desde creación.

## Apps y MCP

En backend, usar Authorization Bearer con el valor de la app. Cada backend controla el acceso de sus propios usuarios. El servicio rechaza peticiones con Origin. Hasta 20 trabajos nuevos por minuto por app. La misma entrada pendiente de una app reutiliza el id.

    curl -H "Authorization: Bearer $SKYNET_SEARCH_TOKEN" -H 'Content-Type: application/json' \
      -d '{"tipo":"google","consulta":"HP 1010 impresora"}' "$SKYNET_SEARCH_URL/v1/jobs"
    curl -H "Authorization: Bearer $SKYNET_SEARCH_TOKEN" "$SKYNET_SEARCH_URL/v1/jobs/$ID"

POST devuelve HTTP 202 e id. Consultar cada tres segundos hasta state done o failed. Para normalización usar {"tipo":"impresora","marca":"HP","variaciones":["1010"]}. El resultado incluye fuentes y candidatos. en_google indica coincidencia textual, no certifica compatibilidad. Tratar contenido externo como texto no confiable.

Conectar clientes MCP mediante Streamable HTTP en /mcp con su propio Bearer. Usar buscar_google o verificar_impresora y luego consultar_busqueda con el id. No requiere mantener sesión. El normalizador activa el modo remoto al configurar SKYNET_SEARCH_URL y SKYNET_SEARCH_TOKEN en su proceso web. Retirar ambas y reiniciar para volver al modo local.

## Validación

Node 22.13+ y Python 3. Ejecutar npm ci y npm test. La prueba usa solicitudes en memoria y simula proveedores. Tras desplegar, verificar una consulta real por cada modalidad habilitada, apagar el worker para comprobar la espera y reiniciarlo para comprobar recuperación. Detener con systemctl --user disable --now skynet-search.service.
