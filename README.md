# GESAC — Sistema de Gestión Administrativa Condominal

Sistema web para la administración integral de condominios, plazas comerciales, unidades habitacionales y propiedades en renta: cobranza, facturación fiscal (CFDI), gastos, presupuestos y reportes financieros en tiempo real.

**Sitio comercial:** https://www.devsoftheron.com.mx

## Apps móviles

| Plataforma | Estado | Enlace |
|---|---|---|
| iOS | Publicada | [App Store — Gesac Condominos](https://apps.apple.com/us/app/gesac-condominos/id6756532273) |
| Android | En pruebas cerradas | [Google Play — MantPro](https://play.google.com/store/apps/details?id=com.jmeb.mantpro) |

## Tabla de contenidos

- [Características principales](#características-principales)
- [Módulos del sistema](#módulos-del-sistema)
- [Asistente Sherlock](#asistente-sherlock)
- [Control de asistencia](#control-de-asistencia)
- [Kiosco, huella y foto al marcar](#kiosco-huella-y-foto-al-marcar)
- [Portal del empleado](#portal-del-empleado)
- [Portal de acceso a condóminos](#portal-de-acceso-a-condóminos)
- [Portal de acceso externo](#portal-de-acceso-externo)
- [Licencia](#licencia)

## Características principales

- Gestión de cartera de cobranza para locales comerciales, áreas comunes, casas, departamentos y bodegas
- Facturación masiva mensual con generación automática de cuotas
- Timbrado fiscal CFDI 4.0 (México) vía Facturama
- Cobro en línea con tarjeta a través de Stripe
- Generación de reportes en PDF (WeasyPrint) y Excel (OpenPyXL)
- Dashboards financieros: ingresos vs. gastos, estado de resultados, presupuesto vs. real
- Multiempresa / multicondominio desde un solo panel de administrador
- Apps móviles nativas para administradores y condóminos
- Sistema de tickets de soporte y avisos del condominio
- Espacio de publicidad institucional como fuente de ingreso adicional
- **Asistente conversacional "Sherlock"** con IA para altas rápidas y consultas, con acceso escalonado por membresía (Plus / Premium)
- **Control de asistencia con geolocalización**, checador digital vía link único por empleado (sin necesidad de app), detección automática de retardos y faltas, turnos y descansos, control de jornada y horas extra conforme a la reforma laboral 2026–2030, y saldo de vacaciones por antigüedad
- **Marcar sin usar el celular del empleado**: kiosco de empresa con PIN personal (tablet en la entrada), verificación opcional con huella o Face ID del celular y foto opcional al marcar en el kiosco
- **Portal del empleado** (mismo link del checador) para consultar sus vacaciones y solicitar vacaciones, permisos y préstamos, con autorización desde GESAC
- **Portal de acceso a condóminos**, con login propio, para consultar estado de cuenta, pagar facturas en línea y timbrar
- **Portal de acceso externo** para empresas administradoras y comités (con suscripción mensual vía Stripe)
- **Módulo de estacionamiento** con cortes Z automáticos y facturación
- **Cobros por estado de cuenta bancario** con extracción de abonos via IA (Anthropic Claude)
- **Wizard de configuración** guiado al crear una nueva empresa
- Diseño responsive para dispositivos móviles en portal y login

## Módulos del sistema

1. **Propiedades** — locales comerciales: cobranza, facturación, notas de crédito
2. **Áreas comunes** — cobranza, contratos de uso, facturación
3. **Facturación** — alta de clientes, generación masiva de cuotas
4. **Actualización de cuotas** — locales y áreas comunes
5. **Gastos** — registro mensual, proveedores, empleados
6. **Caja chica** — vales y gastos menores
7. **Otros ingresos** — ingresos distintos a cuotas
8. **Cartera de cobranza** — adeudos en gráficos por tipo de cartera
9. **Presupuestos** — matriz de ingresos y gastos presupuestados
10. **Estadísticas y gráficos** — dashboards de adeudos, ingresos, gastos y comparativas
11. **Estacionamiento** — cortes Z semanales/quincenales/mensuales con operador externo, generación automática de factura y cobro
12. **Cobros por estado de cuenta** — carga de PDF bancario, extracción de abonos con IA (Claude API), matching con clientes y asignación a facturas
13. **Configuración** — wizard de alta de empresa (datos generales + cuenta bancaria), carga inicial de clientes, locales, contratos, saldos
14. **Asistente Sherlock** — asistente conversacional con IA para altas rápidas (clientes, proveedores, empleados, cuentas bancarias, cuentas de gastos) y búsqueda/cobro de facturas, con control de acceso por nivel de membresía
15. **Control de asistencia y nómina** — checador digital vía GPS con link único por empleado, turnos y descansos, horas y jornada (alertas de tope semanal, horas extra al doble y al triple), vacaciones, incidencias y préstamos con formatos PDF, portal del empleado y reporte con exportación a Excel para nómina
16. **Ayuda** — manuales y soporte

## Asistente Sherlock

Asistente conversacional con IA integrado en el sistema (widget flotante disponible en todas las pantallas), pensado para agilizar tareas repetitivas de captura sin salir del flujo de trabajo.

### Capacidades
- Alta de clientes, proveedores y empleados por conversación guiada (paso a paso, con validación y detección de duplicados)
- Alta de cuentas bancarias y cuentas de gastos
- Búsqueda del estatus de una factura por local, área común o cliente, con reporte de saldo pendiente
- Asignación de cobros a facturas encontradas, con actualización automática del estatus
- Normalización automática de datos (mayúsculas/minúsculas, formato de nombre, RFC, email)

### Control de acceso por membresía
- **Demo**: sin acceso al asistente — se le explica el requerimiento y se ofrece actualizar de plan
- **Plus**: alta de clientes, proveedores y empleados
- **Premium**: todas las funciones, incluyendo cuentas bancarias, cuentas de gastos, y búsqueda/cobro de facturas

El botón de actualización de plan, cuando aplica, dispara directamente el checkout de Stripe (sesión creada del lado del servidor, redirección a la página de pago de Stripe).

## Control de asistencia

Checador digital para empleados, con validación de ubicación por GPS, pensado para operar sin necesidad de instalar una app ni crear cuentas de usuario adicionales.

### Cómo funciona
- Cada empleado tiene un **link único y permanente** (identificado por token, sin login) que se comparte una sola vez, por ejemplo vía WhatsApp desde la lista de empleados
- Al abrir el link, el empleado ve un checador con reloj en vivo y un botón que cambia entre "Marcar entrada" / "Marcar salida" según el estado del día
- El navegador solicita la ubicación GPS al marcar; el sistema calcula la distancia contra la ubicación configurada de la empresa y marca si el registro quedó dentro o fuera del rango permitido
- **Detección automática de retardos**: si la entrada se marca después de la hora esperada más un margen de tolerancia configurable, se genera la incidencia automáticamente
- **Turnos y descansos**: turnos fijos o rotativos con calendario de descansos; el horario esperado respeta descansos y festivos oficiales
- **Horas y jornada**: resumen semanal por empleado contra la jornada legal vigente (48 h en 2026, bajando a 40 h en 2030), con alertas al rebasar los topes de horas extra y separación de extras al doble y al triple
- **Vacaciones**: saldo por antigüedad, fecha final calculada automáticamente (sin descansos ni festivos), validación contra los días disponibles y formato PDF de solicitud (también para permisos y préstamos)
- **Detección de faltas por periodo**: desde el reporte, se puede revisar un rango de fechas completo (ej. un mes, antes del cierre de nómina) y generar automáticamente las faltas de los días sin entrada registrada, respetando ausencias ya justificadas (permiso, vacaciones, incapacidad)

### Reporte de asistencia
- Vista de resumen por empleado (días asistidos, retardos, faltas, % de asistencia) con filtro por rango de fechas y departamento
- Detalle día por día por empleado, incluyendo validación de ubicación de cada checada
- Exportación a Excel, pensada para enviarse al proceso de nómina (GESAC no procesa nómina — el reporte es informativo)

### Privacidad de la ubicación
- La ubicación se usa solo para validar el registro y mostrar a la empresa si el empleado está dentro de la zona; se guarda únicamente la última ubicación conocida, sin historial de recorridos, y solo mientras el checador está abierto
- El checador no muestra al empleado el estado de la ubicación salvo que haya un problema (por ejemplo, permiso negado)
- Está descrito en la [Política de Privacidad](https://www.devsoftheron.com.mx/politica_privacidad_gesac_condominos)

## Kiosco, huella y foto al marcar

Alternativas al checador personal para empresas cuyos empleados no tienen celular, o que prefieren no usar el celular personal. Requieren el módulo de nómina y funcionan sin instalar apps.

### Kiosco con PIN (`/asistencia/kiosco/<token>/`)
- Una tablet o celular de la empresa en la entrada: el empleado teclea su **PIN de 6 dígitos** y elige entrada, salida a comer, regreso o salida; solo ve los botones que le corresponden
- Se administra en **Nómina → Kioscos de asistencia**: crear kioscos, copiar su link, activar/desactivar y generar un link nuevo (si se pierde la tablet)
- El PIN se genera en **Empleados** (botón de llave) y se muestra una sola vez; solo se guarda una huella HMAC con la `SECRET_KEY` (si cambia, hay que regenerar los PIN). Es único por empresa y no se asignan PIN triviales
- Tras 5 PIN incorrectos el kiosco se bloquea 5 minutos; la pantalla se reinicia sola tras 20 s sin uso
- Las marcas del kiosco no guardan ubicación (quedan sin validar rango) y registran desde qué kiosco se hicieron
- Comparte la lógica de marcado con el checador personal (`_marcar_entrada`, `_marcar_salida`, etc. en `empleados/views_asistencia.py`)

### Huella o Face ID del celular (WebAuthn)
- Opcional por empresa, en **Nómina → Verificación biométrica**. El empleado toca "Activar huella / Face ID" en su checador y, desde entonces, verifica con la huella o el rostro de su celular antes de cada marca
- La huella o el rostro **nunca salen del celular**: el servidor solo guarda la llave pública (`CredencialBiometrica`). Usa la librería `webauthn`
- Quien aún no se registra sigue marcando normal; el administrador puede reiniciar el registro de un empleado (por ejemplo, si cambia de celular) y ve quién ya lo activó
- Requiere HTTPS y abrir el link en Chrome o Safari. No aplica al kiosco

### Foto al marcar en el kiosco
- Opcional por kiosco (apagada por defecto): toma una foto en la entrada y la salida como evidencia, sin reconocimiento facial
- Las fotos se guardan reducidas (JPEG de máximo 320 px) en la base de datos, las ve solo el administrador de la empresa (filtro por empleado y fecha) y se **borran solas a los 30 días** (también con `python manage.py limpiar_fotos_kiosco`)
- Si la cámara falla o se niega el permiso, la marca se registra igual, sin foto
- El kiosco avisa en pantalla cuando toma fotos; la empresa debe informar a su personal. Está descrito en la [Política de Privacidad](https://www.devsoftheron.com.mx/politica_privacidad_gesac_condominos)

## Portal del empleado

Cada empleado tiene un portal personal en el mismo link único de su checador (`/asistencia/portal/<token>/`), sin login ni PIN: el link es la credencial y solo funciona con el empleado activo y el módulo de nómina de su empresa.

### Qué hace
- Muestra sus días de vacaciones (corresponden, usados y disponibles), su periodo vigente y el historial
- Permite solicitar vacaciones (con fecha final y regreso calculados, y bloqueo si pide más días de los disponibles, contando las pendientes), permisos y préstamos
- Descarga del formato PDF de cada solicitud (con folio `SOL-` mientras está pendiente)
- La empresa autoriza o rechaza desde **Nómina → Solicitudes de empleados**; al aprobar vacaciones o permiso se crea la incidencia, y los préstamos entran como pendientes a la lista de préstamos
- La campanita del sistema avisa de las solicitudes por autorizar

## Portal de acceso a condóminos, inquilinos y propietarios

Portal independiente, con su propio sistema de login (modelo de acceso propio, sin usuario de Django — al estilo de `UsuarioAcceso` del portal externo, pero separado de él), pensado para que cada condómino consulte y gestione su cuenta sin necesidad de acceso al sistema operativo de GESAC.

### Características
- Consulta de estado de cuenta (cargos, pagos, saldo)
- Pago de facturas en línea
- Timbrado de comprobantes fiscales (CFDI)

## Portal de acceso empreesas de administracion y miembros de comites

Portal independiente en `/portal/` para empresas administradoras y comités de condominios que no son usuarios operativos del sistema.

### Características
- Registro propio sin crear usuario de Django — modelo `UsuarioAcceso` completamente independiente
- Autenticación por sesión propia (`ua_id` en sesión)
- Suscripción mensual vía Stripe (planes Básico $299, Profesional $499, Enterprise $999 + IVA)
- Upgrade de plan desde el dashboard con un clic
- Panel del superusuario para aprobar accesos y configurar permisos por empresa
- Reportes disponibles: Estado de Resultados, Cartera de Cobranza, Ingresos vs Gastos
- Recuperación de contraseña por email con token propio (sin auth_views de Django)
- Diseño responsive con sidebar colapsable en móvil
- Navbar independiente del sistema principal (sin acceso al sistema operativo)

### Planes

| Plan | Precio | Condominios |
|---|---|---|
| Plus | $699/mes + IVA | hasta 3 condominios |
| Premium | $999/mes + IVA | Ilimitados |


## Licencia

Ver [LICENSE.TXT](./LICENSE.TXT).

## Contacto y soporte

Para soporte o información comercial, visitar [Dev Soft Heron](https://www.devsoftheron.com.mx).
