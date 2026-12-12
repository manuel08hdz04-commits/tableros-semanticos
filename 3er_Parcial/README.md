# 🌳 Tablero semántico a partir de reglas en español

Aplicación web (Streamlit) que convierte reglas escritas en español a lógica proposicional, construye el **tablero semántico (tableaux)** y permite razonar sobre la base de conocimiento: hacer preguntas, encadenar reglas **hacia adelante** y **hacia atrás**, y manejar todo **por voz**.

```
texto en español → proposiciones (p, q, r…) → fórmulas (¬ ∧ ∨ → ↔)
                 → tablero semántico → ramas abiertas (mundos posibles) / cerradas (✕)
```

Se asume que **todas las reglas son verdaderas** y se buscan las condiciones en las que se cumplen a la vez.

## Contenido

1. [Características](#características)
2. [Instalación](#instalación)
3. [Cómo escribir reglas](#cómo-escribir-reglas)
4. [Recorrido por la interfaz](#recorrido-por-la-interfaz)
5. [Encadenamiento hacia adelante](#-encadenamiento-hacia-adelante)
6. [Encadenamiento hacia atrás](#-encadenamiento-hacia-atrás)
7. [Interfaz de voz](#-interfaz-de-voz)
8. [Guardado de bases y consultas](#guardado-de-bases-y-consultas)
9. [Solución de problemas](#solución-de-problemas)
10. [Archivos que genera la aplicación](#archivos-que-genera-la-aplicación)

---

## Características

- **Analizador de español**: reconoce «y», «o», «no», «si … entonces …», «si y solo si» y «no es cierto que …».
- **Tablero semántico** interactivo (Plotly) con expansión paso a paso, ramas cerradas (✕) y abiertas (●).
- **Exportación del árbol** como imagen PNG o SVG, y como HTML interactivo.
- **Motor SAT exacto** (Tseitin + DPLL): resuelve bases grandes donde el tablero completo sería exponencial.
- **Preguntas**: indica qué *se deduce*, qué *se descarta* y qué queda *indeterminado*.
- **Encadenamiento hacia adelante y hacia atrás**, con explicación regla por regla.
- **Voz**: dictar reglas, hechos, preguntas y metas, y escuchar las respuestas.
- **Persistencia en SQLite**: bases de conocimiento, resultados e historial de consultas.

---

## Instalación

### Requisitos

- **Python 3.9 o superior**
- Un navegador moderno. Para la voz: **Google Chrome o Microsoft Edge**.

### Pasos

1. Coloca el script (por ejemplo `tablero_semantico.py`) en una carpeta propia.

2. *(Recomendado)* crea un entorno virtual:

   ```bash
   python -m venv .venv

   # Linux / macOS
   source .venv/bin/activate

   # Windows (PowerShell)
   .venv\Scripts\Activate.ps1
   ```

3. Instala las dependencias:

   ```bash
   pip install streamlit plotly pandas matplotlib
   ```

   | Paquete | Para qué se usa |
   |---|---|
   | `streamlit` | Interfaz web |
   | `plotly` | Dibujo interactivo del árbol |
   | `pandas` | Tablas |
   | `matplotlib` | Exportar el árbol a PNG/SVG (opcional, pero recomendado) |

   > Usa una versión **reciente de Streamlit**: el código llama a `st.plotly_chart(..., width="content")`, que no existe en versiones antiguas. Si ves un error con ese argumento, actualiza con `pip install -U streamlit`.

4. Ejecuta la aplicación:

   ```bash
   streamlit run tablero_semantico.py
   ```

   Se abrirá en `http://localhost:8501`.

No hace falta instalar nada para la voz (ni PyAudio ni pyttsx3): usa el micrófono y el altavoz del **navegador**.

---

## Cómo escribir reglas

Escribe **una regla o hecho por línea** (también se aceptan `;` o `.` como separador).

| Escribes | Significa |
|---|---|
| `y` | ∧ (conjunción) |
| `o` | ∨ (disyunción) |
| `no …` | ¬ (negación) |
| `si A entonces B` | A → B |
| `A si y solo si B` | A ↔ B |
| `no es cierto que …` | ¬ de toda la oración |

**Precedencia** (de menor a mayor): `si y solo si` < `si… entonces` < `o` < `y` < `no`.

### Ejemplo

```
Si es de día, entonces voy a trabajar
Si llueve, entonces no voy a trabajar
Es de día
```

### Reglas importantes

- **La misma idea debe escribirse igual** en todas las líneas. Se ignoran mayúsculas, acentos y puntuación final, pero «voy a trabajar» y «voy al trabajo» son proposiciones *distintas*.
- Cada proposición simple recibe una letra (`p`, `q`, `r`…). Verás la tabla en «1. Átomos».
- **Herencia del verbo**: «tiene fiebre y tos» se interpreta como «tiene fiebre **y tiene** tos».
- Un «si» necesita su «entonces»; si falta, la app lo avisa.
- Un **hecho** es simplemente una regla de una sola proposición (`Es de día`, `No llueve`).

La barra lateral incluye **ejemplos** cargables (día/lluvia, inconsistente, todos los conectivos, diagnóstico de enfermedades y un caso de 16 reglas).

---

## Recorrido por la interfaz

Debajo del editor de reglas aparecen los **Hechos conocidos** y cuatro pestañas:

| Pestaña | Qué hace |
|---|---|
| 🌳 **Tablero** | Árbol semántico con slider de pasos, resultado (consistente/inconsistente) y mundos posibles |
| 💬 **Preguntas** | Responde si una proposición o fórmula *se deduce*, *se refuta* o es *indeterminada* |
| 🔗 **Encadenamiento** | Hacia adelante y hacia atrás |
| 💾 **Guardado** | Guardar bases y consultar su historial |

### Hechos conocidos

Panel compartido por **Preguntas** y **Encadenamiento**. Puedes:

- marcar proposiciones como **verdaderas** o **falsas** con los selectores, y/o
- escribir **otros hechos** (uno por línea, igual que en las reglas).

Si marcas lo mismo como V y F, o escribes un hecho que no aparece en las reglas, la app te avisa.

### Preguntas

Escribe una proposición o fórmula («Tiene covid», «Tiene gripe o tiene covid») o elígela de la lista. La respuesta es:

- ✅ **Se deduce**: es verdadera en todos los mundos que cumplen reglas y hechos.
- 🚫 **Se refuta**: es falsa en todos esos mundos.
- ❓ **Indeterminada**: depende del mundo (se muestran un ejemplo donde es V y otro donde es F).

Además se muestra el estado de cada proposición, la cadena de reglas aplicadas y el árbol de refutación de la consulta.

---

## ➡️ Encadenamiento hacia adelante

**Idea:** parte de los **hechos** y dispara, en orden, cada regla cuyas condiciones ya se cumplen, hasta que no se pueda concluir nada más.

### Cómo usarlo

1. Escribe las reglas.
2. En **Hechos conocidos**, indica qué sabes (por ejemplo, marca «Es de día» como verdadero). Las reglas de una sola proposición también cuentan como hechos.
3. Abre la pestaña **🔗 Encadenamiento → ➡️ Hacia adelante**.

### Qué muestra

- **Orden en que se disparan las reglas**, agrupado por rondas:
  - *Datos iniciales (hechos)*.
  - *Ronda 1, 2, …*: cada regla indica por qué se disparó, qué concluye y el tipo de inferencia (**modus ponens**, **modus tollens** o regla general).
- **Conclusiones**: proposiciones verdaderas ✅, falsas 🚫 y sin determinar ❓, más una tabla con el valor (V / F / ?) de cada una.
- **Reglas que no se pudieron disparar**: qué datos faltan para activarlas.
- **Contradicciones**: si dos hechos chocan o una regla queda violada, se señala con ⚠️ indicando la regla.
- Botón 🔊 para escuchar el resumen.

### Ejemplo

Con las reglas del ejemplo día/lluvia y el hecho «Es de día»:

1. **Hecho:** `p = V` (es de día)
2. **R1** se dispara (modus ponens) → `q = V` (voy a trabajar)
3. **R2** se dispara (modus tollens): como voy a trabajar, **no** llueve → `r = F`

> El encadenamiento convierte cada regla a cláusulas, por lo que también cubre reglas con `∧`, `∨` y `↔`, no solo «A → B». Es una inferencia **directa**: no hace razonamiento por casos (para eso está la pestaña Preguntas, que usa el motor SAT).

---

## ⬅️ Encadenamiento hacia atrás

**Idea:** eliges una **meta** y el sistema busca reglas que la concluyan; luego demuestra, una por una, las submetas que esas reglas necesitan.

### Cómo usarlo

1. Escribe las reglas y, si quieres, los hechos conocidos.
2. Abre **🔗 Encadenamiento → ⬅️ Hacia atrás**.
3. Escribe la **meta** en español («Voy a trabajar», «No voy a trabajar», «Tiene gripe o tiene covid») o elígela de la lista.

### Posibles respuestas

| Respuesta | Significado |
|---|---|
| ✅ **Se puede demostrar** | Hay una cadena de reglas y hechos que prueba la meta |
| 🚫 **No** (se demuestra lo contrario) | Se prueba la negación de la meta |
| 🔎 **Se deduce por casos** | No sale por encadenamiento directo, pero el motor SAT confirma que se deduce (o se refuta) |
| ❓ **No se puede demostrar** | Faltan datos; se indican qué proposiciones habría que conocer |
| ⚠️ **Inconsistente** | Reglas y hechos se contradicen |

### Árbol «Cadena de reglas y submetas»

Se muestra anidado con iconos:

- ✅ submeta demostrada · ❌ submeta que falló
- «es un hecho (H1)» · «se concluye con **R2** … (modus tollens); hay que demostrar: …»
- Para metas con `y` hay que demostrar **las dos partes**; con `o` basta **una**.
- Se detectan razonamientos circulares y se descartan.

---

## 🎙️ Interfaz de voz

Está en el panel desplegable **«🎙️ Voz»** en la parte superior de la página.

### Requisitos

- **Chrome o Edge** (el reconocimiento de voz de Firefox/Safari no es compatible con esta función).
- **Conexión a internet** (el navegador usa su servicio de reconocimiento).
- Dar **permiso de micrófono** al sitio cuando el navegador lo pida. Funciona en `localhost`.

### Uso básico

1. Elige el **idioma** (`es-MX`, `es-ES`, `es-AR`, `es-CO`, `es-US`, `es-CL`).
2. Elige **qué vas a dictar** (ver modos abajo).
3. Pulsa **🎤 Hablar**, di tu frase y espera: el botón se detiene solo al terminar, o pulsa de nuevo para parar.
4. El sistema ejecuta el comando, actualiza la pantalla y **responde en voz alta**.

Botones: **🎤 Hablar**, **🔊 Repetir respuesta** y **🔇 Callar**. Debajo se guarda un registro de las últimas conversaciones («Tú» / «Sistema»).

### Modos

| Modo | Comportamiento |
|---|---|
| **Automático** | Detecta la palabra clave al inicio de la frase |
| **Regla** / **Hecho** / **Pregunta** / **Meta (hacia atrás)** | Todo lo que digas se toma como ese tipo; no hace falta decir la palabra clave |

### Comandos (modo Automático)

| Dices | Qué hace |
|---|---|
| «**regla** si llueve entonces no voy a trabajar» | Añade la regla al editor |
| «**hecho** llueve» | Añade el hecho (debe coincidir con una proposición de las reglas) |
| «**pregunta** voy a trabajar» | Rellena la pregunta (también: «es cierto que …») |
| «**meta** voy a trabajar» | Demuestra la meta hacia atrás (también: «demuestra…», «prueba…», «puedes demostrar…») |
| «**deduce**» | Ejecuta el encadenamiento hacia adelante y lo lee en voz alta (también: «infiere», «qué se deduce», «encadenamiento hacia adelante») |
| «**lee las reglas**» | Lee todas las reglas numeradas |
| «**borra los hechos**» | Vacía los hechos conocidos |

### Ejemplo de sesión

> 🗣️ «regla si es de día entonces voy a trabajar» → 🤖 «Regla agregada. Ahora hay 1 reglas y 2 proposiciones.»
> 🗣️ «hecho es de día» → 🤖 «Hecho agregado: es de día.»
> 🗣️ «deduce» → 🤖 «Datos iniciales: … Paso 1: la regla 1 se dispara porque …, y se concluye que voy a trabajar.»
> 🗣️ «meta voy a trabajar» → 🤖 «Sí, se puede demostrar que voy a trabajar. …»

### Consejos

- Las frases deben coincidir con las proposiciones de las reglas. Si dices algo que no existe en ellas, el sistema responde que «no coincide con ninguna proposición».
- Si el reconocedor se equivoca con una palabra, corrige la regla o el hecho en pantalla.
- Si la voz no suena, revisa el volumen y que no haya otra pestaña usando el sintetizador.
- Además de este panel, las pestañas **Preguntas** y **Encadenamiento** incluyen un botón **🔊 Leer en voz alta** para escuchar sus resultados sin micrófono.

---

## Guardado de bases y consultas

En la pestaña **💾 Guardado**:

- **Guardar / actualizar** una base con un nombre (si el nombre ya existe, se actualiza y se conserva su historial).
- **Cargar** o **eliminar** bases guardadas (la eliminación pide confirmación).
- Ver el **resultado guardado** (consistente/inconsistente y mundos posibles) y el **historial de consultas**.

Para guardar una consulta desde **Preguntas** («💾 Guardar esta consulta»), la base debe estar guardada y sin cambios respecto al editor.

Todo se almacena en `tablero_semantico.db` (SQLite), junto al script.

---

## Solución de problemas

| Problema | Solución |
|---|---|
| `TypeError` en `st.plotly_chart` por `width` | Actualiza Streamlit: `pip install -U streamlit` |
| «Falta matplotlib» al generar la imagen | `python -m pip install matplotlib` y reinicia Streamlit |
| «Esa frase no coincide con ninguna proposición» | Escríbela igual que en las reglas (mayúsculas y acentos no importan; las palabras sí) |
| El tablero dice que supera el límite de nodos | Sube el **Límite de nodos** en la barra lateral. Mientras tanto, resultado y preguntas siguen siendo exactos gracias al motor SAT |
| El micrófono no funciona | Usa Chrome/Edge, permite el micrófono en el candado de la barra de direcciones y verifica tu conexión a internet |
| Error de voz `not-allowed` | El navegador bloqueó el micrófono: habilítalo para `localhost` |
| El árbol es enorme y lento | Con más de ~700 nodos se desactiva el gráfico interactivo: usa **Generar imagen (PNG/SVG)** |

---

## Archivos que genera la aplicación

```
tablero_semantico.py        ← el script
tablero_semantico.db        ← base de datos SQLite (se crea sola)
voz_componente/index.html   ← componente de voz (se crea sola)
```

Puedes borrar `tablero_semantico.db` para empezar de cero (perderás las bases y consultas guardadas).

---

## Cómo funciona (resumen técnico)

- **Tablero**: reglas α (no ramifican) primero; entre las β se elige la que menos hace crecer el árbol, priorizando las que cierran ramas.
- **SAT**: transformación de Tseitin a CNF + DPLL con propagación unitaria. Una pregunta φ *se deduce* si `reglas + hechos + ¬φ` es insatisfacible, y *se refuta* si `reglas + hechos + φ` lo es.
- **Encadenamiento**: cada regla pasa a forma normal negativa y luego a cláusulas, de modo que un mismo motor cubre modus ponens, modus tollens y reglas con ∧, ∨ y ↔.