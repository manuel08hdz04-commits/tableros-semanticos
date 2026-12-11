# -*- coding: utf-8 -*-
# -*- coding: utf-8 -*-
"""
Tablero semántico (tableaux) a partir de reglas en español.

Uso:
    pip install streamlit plotly pandas matplotlib
    streamlit run tablero_semantico.py

Flujo:
    texto en español -> proposiciones simples (p, q, r...) -> fórmulas (¬ ∧ ∨ → ↔)
    -> tablero semántico (se supone que TODAS las reglas son verdaderas)
    -> ramas abiertas (mundos posibles) / ramas cerradas (✕)

Novedades:
    * Persistencia en SQLite (archivo tablero_semantico.db junto a este script):
      bases de conocimiento, su resultado y el historial de consultas.
    * Panel de preguntas: se dan hechos (síntomas, por ejemplo) y/o una pregunta,
      y el sistema responde qué SE DEDUCE, qué se DESCARTA y qué queda INDETERMINADO.
      Una pregunta φ se deduce si (reglas + hechos + ¬φ) es insatisfacible;
      se refuta si (reglas + hechos + φ) es insatisfacible.
    * Motor SAT exacto (Tseitin + DPLL): resuelve bases grandes donde el tablero completo
      sería exponencial (2^n ramas). En ese caso el árbol solo muestra el inicio del desarrollo.
    * «tiene fiebre y tos» se interpreta como «tiene fiebre y tiene tos».
    * El tablero expande primero las reglas que cierran ramas (los hechos podan el árbol).
    * Exportación del árbol como imagen PNG/SVG (requiere: pip install matplotlib).
    * Encadenamiento hacia ADELANTE (orden en que se dispara cada regla) y hacia ATRÁS (demostrar una meta).
    * Interfaz de voz en el navegador (Web Speech API, Chrome/Edge): dictar y escuchar respuestas.
"""

import copy
import json
import os
import re
import sqlite3
import sys
import time
import itertools
import unicodedata
from contextlib import closing
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components

# ----------------------------------------------------------------------------
# 1. FÓRMULAS (árbol sintáctico con tuplas)
#    ('atomo', 'p') | ('no', f) | ('y', a, b) | ('o', a, b) | ('si', a, b) | ('sii', a, b)
# ----------------------------------------------------------------------------
SIMBOLOS = {"y": "∧", "o": "∨", "si": "→", "sii": "↔"}


def a_texto(f):
    """Convierte una fórmula a texto, con paréntesis solo cuando hacen falta."""
    tipo = f[0]
    if tipo == "atomo":
        return f[1]
    if tipo == "no":
        hijo = f[1]
        if hijo[0] in ("atomo", "no"):
            return "¬" + a_texto(hijo)
        return "¬(" + a_texto(hijo) + ")"

    def envolver(h):
        if h[0] in ("atomo", "no"):
            return a_texto(h)
        if h[0] == tipo and tipo in ("y", "o"):  # asociativos: p ∧ q ∧ r
            return a_texto(h)
        return "(" + a_texto(h) + ")"  # cualquier otra combinación: paréntesis explícitos

    return f"{envolver(f[1])} {SIMBOLOS[tipo]} {envolver(f[2])}"


def evaluar(f, asignacion):
    tipo = f[0]
    if tipo == "atomo":
        return asignacion.get(f[1], False)
    if tipo == "no":
        return not evaluar(f[1], asignacion)
    a, b = evaluar(f[1], asignacion), evaluar(f[2], asignacion)
    return {"y": a and b, "o": a or b, "si": (not a) or b, "sii": a == b}[tipo]


# ----------------------------------------------------------------------------
# 2. ANALIZADOR DE LENGUAJE NATURAL (español)
# ----------------------------------------------------------------------------
LETRAS = list("pqrstuvwxyzabcdefghijklmno")


def sin_acentos(texto):
    """Quita acentos carácter por carácter (conserva la longitud)."""
    salida = []
    for c in texto:
        base = "".join(x for x in unicodedata.normalize("NFD", c) if not unicodedata.combining(x))
        salida.append(base[0] if base else c)
    return "".join(salida)


def limpiar(texto):
    texto = texto.strip().strip(".,;:!¡?¿").strip()
    return re.sub(r"\s+", " ", texto)


class TablaAtomos:
    """Misma idea escrita igual -> mismo átomo (se ignoran mayúsculas, acentos y puntuación)."""

    def __init__(self):
        self.por_clave = {}  # clave -> letra
        self.significado = {}  # letra -> texto original

    def obtener(self, texto):
        texto = limpiar(texto)
        if not texto:
            raise ValueError("Hay una proposición vacía (revisa conectores sobrantes).")
        clave = sin_acentos(texto).lower()
        if clave not in self.por_clave:
            n = len(self.por_clave)
            letra = LETRAS[n] if n < len(LETRAS) else f"p{n - len(LETRAS) + 1}"
            self.por_clave[clave] = letra
            self.significado[letra] = texto[0].upper() + texto[1:]
        return self.por_clave[clave]


PAT_SII = r"\s+(?:si\s+y\s+(?:solo|solamente)\s+si|sii)\s+"
PAT_SI = r"^(?:si\s+)?(.+?)\s*,?\s+entonces\s+(.+)$"
PAT_NO_CIERTO = r"^no\s+es\s+(?:cierto|verdad|el\s+caso)\s+que\s+(.+)$"


def _dividir(texto, plano, patron):
    """Divide `texto` en las posiciones donde `patron` coincide en `plano`."""
    partes, inicio = [], 0
    for m in re.finditer(patron, plano):
        partes.append(texto[inicio:m.start()])
        inicio = m.end()
    partes.append(texto[inicio:])
    return partes


def _unir(tipo, formulas):
    resultado = formulas[0]
    for f in formulas[1:]:
        resultado = (tipo, resultado, f)
    return resultado


VERBOS_LISTA = r"(?:tiene|tienen|tengo|tienes|presenta|presentan|siente|sufre|padece)"


def _heredar_verbo(partes):
    """«tiene fiebre y tos» -> «tiene fiebre» y «tiene tos» (el verbo inicial se hereda a las demás partes)."""
    m = re.match(rf"^{VERBOS_LISTA}\s+", sin_acentos(partes[0]).lower())
    if not m:
        return partes
    verbo = partes[0][:m.end()].strip()
    salida = [partes[0]]
    for p in partes[1:]:
        if re.match(rf"^(?:{VERBOS_LISTA}|no)\b", sin_acentos(p).strip().lower()):
            salida.append(p)
        else:
            salida.append(verbo + " " + p.strip())
    return salida


def analizar(texto, atomos):
    """Convierte una oración en español a fórmula. Precedencia (de menor a mayor):
    «si y solo si» < «si… entonces» < «o» < «y» < «no»."""
    texto = limpiar(texto)
    plano = sin_acentos(texto).lower()

    # «si y solo si»  ->  ↔
    partes = _dividir(texto, plano, PAT_SII)
    if len(partes) == 2:
        return ("sii", analizar(partes[0], atomos), analizar(partes[1], atomos))
    if len(partes) > 2:
        raise ValueError(f"Demasiados «si y solo si» en una misma regla: «{texto}»")

    # «si A entonces B»  ->  →
    m = re.match(PAT_SI, plano)
    if m:
        a = texto[m.start(1):m.end(1)]
        b = texto[m.start(2):m.end(2)]
        return ("si", analizar(a, atomos), analizar(b, atomos))
    if re.match(r"^si\s", plano) and "entonces" not in plano:
        raise ValueError(f"Falta «entonces» en: «{texto}»")

    # «no es cierto que ...»  ->  ¬ de toda la oración
    m = re.match(PAT_NO_CIERTO, plano)
    if m:
        return ("no", analizar(texto[m.start(1):m.end(1)], atomos))

    # «o»  ->  ∨
    partes = _dividir(texto, plano, r"\s+o\s+")
    if len(partes) > 1:
        partes = _heredar_verbo(partes)
        return _unir("o", [analizar(p, atomos) for p in partes])

    # «y»  ->  ∧
    partes = _dividir(texto, plano, r"\s+y\s+")
    if len(partes) > 1:
        partes = _heredar_verbo(partes)
        return _unir("y", [analizar(p, atomos) for p in partes])

    # «no ...»  ->  ¬
    if re.match(r"^no\s+\S", plano):
        return ("no", analizar(texto[3:], atomos))

    return ("atomo", atomos.obtener(texto))


def separar_reglas(texto):
    """Una regla por línea (también se aceptan ';' o '.' como separador)."""
    reglas = []
    for linea in re.split(r"[\n;]+", texto):
        for trozo in re.split(r"\.(?:\s+|$)", linea):
            if trozo.strip():
                reglas.append(trozo.strip())
    return reglas


def analizar_existentes(textos, atomos):
    """Analiza textos SIN crear átomos nuevos en `atomos`.
    Devuelve (fórmulas, [significados de proposiciones que no aparecen en las reglas])."""
    copia = copy.deepcopy(atomos)
    formulas = [analizar(t, copia) for t in textos]
    nuevos = [copia.significado[l] for l in copia.significado if l not in atomos.significado]
    return formulas, nuevos


# ----------------------------------------------------------------------------
# 3. TABLERO SEMÁNTICO
# ----------------------------------------------------------------------------
class Nodo:
    def __init__(self, idx, formula, padre=None, etiqueta=""):
        self.idx = idx
        self.formula = formula
        self.padre = padre
        self.hijos = []
        self.etiqueta = etiqueta  # "R1", "R2"... solo en la base de conocimiento
        self.aplicada = None  # número de paso en el que se desarrolló (✓)
        self.cerrada = False  # hoja cerrada (✕)
        self.contradiccion = None
        # átomos verdaderos / falsos en el camino desde la raíz hasta este nodo (para cerrar ramas rápido)
        pos = padre.pos if padre is not None else frozenset()
        ng = padre.neg if padre is not None else frozenset()
        if formula[0] == "atomo":
            pos = pos | {formula[1]}
        elif formula[0] == "no" and formula[1][0] == "atomo":
            ng = ng | {formula[1][1]}
        self.pos, self.neg = pos, ng
        self.clase = None  # clasificación (α/β) en caché


def es_literal(f):
    return f[0] == "atomo" or (f[0] == "no" and f[1][0] == "atomo")


def neg(f):
    return ("no", f)


def clasificar(f):
    """Devuelve (tipo, nombre_regla, ramas). Cada rama es una lista de fórmulas en cadena.
    alfa: una sola rama | beta: varias ramas. None si es literal."""
    if es_literal(f):
        return None
    if f[0] == "y":
        return "alfa", "∧", [[f[1], f[2]]]
    if f[0] == "o":
        return "beta", "∨", [[f[1]], [f[2]]]
    if f[0] == "si":
        return "beta", "→", [[neg(f[1])], [f[2]]]
    if f[0] == "sii":
        return "beta", "↔", [[("y", f[1], f[2])], [("y", neg(f[1]), neg(f[2]))]]
    # f = ¬g con g compuesta
    g = f[1]
    if g[0] == "no":
        return "alfa", "¬¬", [[g[1]]]
    if g[0] == "o":
        return "alfa", "¬∨", [[neg(g[1]), neg(g[2])]]
    if g[0] == "si":
        return "alfa", "¬→", [[g[1], neg(g[2])]]
    if g[0] == "y":
        return "beta", "¬∧", [[neg(g[1])], [neg(g[2])]]
    if g[0] == "sii":
        return "beta", "¬↔", [[("y", g[1], neg(g[2]))], [("y", neg(g[1]), g[2])]]
    raise ValueError("Fórmula desconocida")


class Tablero:
    MAX_NODOS = 1500

    def __init__(self, formulas, limite_pasos=None, max_nodos=None):
        self.max_nodos = max_nodos or self.MAX_NODOS
        self.nodos = []
        self.pend = []  # nodos compuestos aún sin desarrollar (en orden de creación)
        self.pasos = []
        self.truncado = False
        self.completo = False
        self.raiz = None

        ultimo = None
        for i, f in enumerate(formulas):
            ultimo = self._nuevo(f, ultimo, etiqueta=f"R{i + 1}")
        self._revisar_cierre(ultimo)

        while True:
            if limite_pasos is not None and len(self.pasos) >= limite_pasos:
                break
            if len(self.nodos) > self.max_nodos:
                self.truncado = True
                break
            elegido = self._elegir()
            if elegido is None:
                self.completo = True
                break
            self._aplicar(elegido)

    # --- construcción ---------------------------------------------------
    def _nuevo(self, formula, padre, etiqueta=""):
        nodo = Nodo(len(self.nodos) + 1, formula, padre, etiqueta)
        self.nodos.append(nodo)
        if not es_literal(formula):
            self.pend.append(nodo)
        if padre is None:
            self.raiz = nodo
        else:
            padre.hijos.append(nodo)
        return nodo

    def _hojas_abiertas(self, nodo):
        if not nodo.hijos:
            return [] if nodo.cerrada else [nodo]
        hojas = []
        for h in nodo.hijos:
            hojas += self._hojas_abiertas(h)
        return hojas

    def _revisar_cierre(self, hoja):
        comunes = hoja.pos & hoja.neg
        if comunes:
            hoja.cerrada = True
            hoja.contradiccion = sorted(comunes)[0]

    def _clase(self, nodo):
        if nodo.clase is None:
            nodo.clase = clasificar(nodo.formula)
        return nodo.clase

    def _elegir(self):
        """Estrategia: 1) reglas α (no ramifican); 2) entre las β, la que MENOS hace crecer el árbol,
        es decir, la que cierra ramas de inmediato (así los hechos podan el árbol desde el principio)."""
        hojas = self._hojas_abiertas(self.raiz)
        if not hojas:
            return None
        bajo_de, muertos = {}, []
        for nodo in self.pend:
            bajo = hojas if nodo.etiqueta else self._hojas_abiertas(nodo)
            if not bajo:
                muertos.append(nodo)  # todas sus ramas ya cerraron: nunca hará falta desarrollarlo
                continue
            bajo_de[nodo.idx] = bajo
            if self._clase(nodo)[0] == "alfa":
                self.pend = [n for n in self.pend if n not in muertos]
                return nodo
        if muertos:
            quitar = {n.idx for n in muertos}
            self.pend = [n for n in self.pend if n.idx not in quitar]

        mejor, mejor_crec = None, None
        for nodo in self.pend:
            ramas = self._clase(nodo)[2]
            bajo = bajo_de[nodo.idx]
            # sin cierres, cada hoja pasa a tener len(ramas) hojas: crecimiento = len(bajo) * (len(ramas) - 1)
            crec = len(bajo) * (len(ramas) - 1)
            for cadena in ramas:  # las ramas β tienen una sola fórmula
                f = cadena[0]
                if f[0] == "atomo":  # esta rama cierra donde el átomo ya es falso
                    crec -= sum(1 for h in bajo if f[1] in h.neg)
                elif f[0] == "no" and f[1][0] == "atomo":  # ...o donde el átomo ya es verdadero
                    crec -= sum(1 for h in bajo if f[1][1] in h.pos)
            if crec <= 0:  # no hace crecer el árbol (o lo poda): se aplica ya
                return nodo
            if mejor is None or crec < mejor_crec:
                mejor, mejor_crec = nodo, crec
        return mejor

    def _aplicar(self, nodo):
        tipo, regla, ramas = self._clase(nodo)
        paso = len(self.pasos) + 1
        hojas = self._hojas_abiertas(nodo)
        if nodo in self.pend:
            self.pend.remove(nodo)
        for hoja in hojas:
            for cadena in ramas:
                actual = hoja
                for f in cadena:
                    actual = self._nuevo(f, actual)
                self._revisar_cierre(actual)
        nodo.aplicada = paso
        self.pasos.append({
            "paso": paso,
            "fórmula": (nodo.etiqueta + ": " if nodo.etiqueta else "") + a_texto(nodo.formula),
            "regla": regla,
            "tipo": "α (no ramifica)" if tipo == "alfa" else "β (ramifica)",
            "ramas afectadas": len(hojas),
        })

    # --- resultados -------------------------------------------------------
    def hojas(self):
        """Hojas de izquierda a derecha (mismo orden que el dibujo)."""
        resultado = []

        def recorrer(n):
            if not n.hijos:
                resultado.append(n)
            for h in n.hijos:
                recorrer(h)

        recorrer(self.raiz)
        return resultado

    def ramas_abiertas(self):
        return [h for h in self.hojas() if not h.cerrada]

    def ramas_cerradas(self):
        return [h for h in self.hojas() if h.cerrada]

    @staticmethod
    def literales(hoja):
        valores = {}
        n = hoja
        while n is not None:
            f = n.formula
            if f[0] == "atomo":
                valores[f[1]] = True
            elif f[0] == "no" and f[1][0] == "atomo":
                valores[f[1][1]] = False
            n = n.padre
        return valores


# ----------------------------------------------------------------------------
# 3b. SALIDA EN TEXTO
# ----------------------------------------------------------------------------
def modelo_texto(letras, valores):
    return ", ".join(f"{l} = {'V' if valores[l] else 'F'}" if l in valores else f"{l} = libre"
                     for l in letras)


def frase_modelo(significado, letras, valores):
    partes = []
    for l in letras:
        if l in valores:
            t = significado[l]
            t = t[0].lower() + t[1:]
            partes.append(t if valores[l] else "no " + t)
    return "; ".join(partes) if partes else "sin restricciones"


def _etiqueta_texto(n):
    t = (n.etiqueta + ": " if n.etiqueta else "") + a_texto(n.formula)
    return t + (" ✓" if n.aplicada is not None else "")


def _emitir(nodo, p1, p2):
    salida, actual, primero = [], nodo, True
    while True:
        salida.append((p1 if primero else p2) + _etiqueta_texto(actual))
        primero = False
        if len(actual.hijos) == 1:
            actual = actual.hijos[0]
            continue
        break
    if not actual.hijos:
        if actual.cerrada:
            c = actual.contradiccion
            salida.append(p2 + f"✕ rama cerrada ({c} y ¬{c})")
        else:
            salida.append(p2 + "● rama abierta")
    else:
        for i, h in enumerate(actual.hijos):
            ultimo = i == len(actual.hijos) - 1
            salida += _emitir(h, p2 + ("└── " if ultimo else "├── "), p2 + ("    " if ultimo else "│   "))
    return salida


def informe_texto(atomos, tablero):
    letras = list(atomos.significado)
    lineas = ["=== ÁRBOL SEMÁNTICO ===", "(✓ fórmula aplicada, ✕ rama cerrada, ● rama abierta)", ""]
    lineas += _emitir(tablero.raiz, "", "")
    abiertas, cerradas = tablero.ramas_abiertas(), tablero.ramas_cerradas()
    lineas += ["", "=== RESULTADO ==="]
    if not abiertas:
        lineas.append(f"La base es INCONSISTENTE: las {len(cerradas)} rama(s) se cierran. "
                      "Ninguna asignación hace verdaderas todas las reglas.")
    else:
        lineas.append(f"La base es CONSISTENTE: {len(abiertas)} rama(s) abierta(s) y {len(cerradas)} cerrada(s).")
        for i, hoja in enumerate(abiertas, 1):
            v = Tablero.literales(hoja)
            lineas += ["", f"Rama abierta {i}: {modelo_texto(letras, v)}",
                       f"Todas las reglas se cumplen cuando: {frase_modelo(atomos.significado, letras, v)}."]
    return "\n".join(lineas)


def resumen_resultado(atomos, formulas, tablero):
    """Resumen serializable (JSON) de la base, para guardarlo en la base de datos.
    Si el tablero es demasiado grande se usa el motor SAT y se guardan mundos de ejemplo."""
    letras = list(atomos.significado)
    if tablero.completo:
        abiertas = tablero.ramas_abiertas()
        modelos = []
        for hoja in abiertas:
            v = Tablero.literales(hoja)
            modelos.append({"asignacion": modelo_texto(letras, v),
                            "se_cumple_cuando": frase_modelo(atomos.significado, letras, v)})
        return {"consistente": bool(abiertas), "completo": True, "ramas_abiertas": len(abiertas),
                "ramas_cerradas": len(tablero.ramas_cerradas()), "atomos": atomos.significado,
                "modelos": modelos}
    motor = MotorSAT(formulas)
    ejemplos = mundos_ejemplo(motor, letras, 5)
    modelos = [{"asignacion": ", ".join(f"{l} = {'V' if m[l] else 'F'}" for l in letras if l in m),
                "se_cumple_cuando": frase_verdaderas(atomos.significado, letras, m)} for m in ejemplos]
    return {"consistente": bool(ejemplos), "completo": False, "ramas_abiertas": None,
            "ramas_cerradas": None, "atomos": atomos.significado, "modelos": modelos}


# ----------------------------------------------------------------------------
# 3c. INFERENCIA: PREGUNTAS SOBRE LA BASE DE CONOCIMIENTO
# ----------------------------------------------------------------------------
def hechos_literales(formulas):
    """Átomos dados directamente como hechos (p -> True, ¬p -> False)."""
    dados = {}
    for f in formulas:
        if f[0] == "atomo":
            dados[f[1]] = True
        elif f[0] == "no" and f[1][0] == "atomo":
            dados[f[1][1]] = False
    return dados


# --- Motor SAT exacto: no construye el árbol, así que no se vuelve exponencial en memoria ---
class Codificador:
    """Transformación de Tseitin: convierte fórmulas a cláusulas CNF (equisatisfacibles).
    Las variables auxiliares solo definen subfórmulas, no restringen los átomos originales."""

    def __init__(self):
        self.nvars = 0
        self.var_atomo = {}  # letra -> número de variable
        self.clausulas = []
        self._cache = {}

    def _nueva(self):
        self.nvars += 1
        return self.nvars

    def literal(self, f):
        """Devuelve un literal (entero con signo) equivalente a la fórmula f."""
        if f in self._cache:
            return self._cache[f]
        t = f[0]
        if t == "atomo":
            if f[1] not in self.var_atomo:
                self.var_atomo[f[1]] = self._nueva()
            lit = self.var_atomo[f[1]]
        elif t == "no":
            lit = -self.literal(f[1])
        else:
            a, b = self.literal(f[1]), self.literal(f[2])
            v = self._nueva()
            if t == "y":  # v <-> (a ∧ b)
                self.clausulas += [[-v, a], [-v, b], [v, -a, -b]]
            elif t == "o":  # v <-> (a ∨ b)
                self.clausulas += [[-v, a, b], [v, -a], [v, -b]]
            elif t == "si":  # v <-> (¬a ∨ b)
                self.clausulas += [[-v, -a, b], [v, a], [v, -b]]
            else:  # sii: v <-> (a <-> b)
                self.clausulas += [[-v, -a, b], [-v, a, -b], [v, a, b], [v, -a, -b]]
            lit = v
        self._cache[f] = lit
        return lit

    def afirmar(self, f):
        self.clausulas.append([self.literal(f)])


def _propagar(clausulas, asign):
    """Propagación unitaria. False si hay una cláusula imposible de satisfacer."""
    cambio = True
    while cambio:
        cambio = False
        for c in clausulas:
            libres, satisfecha = [], False
            for l in c:
                v = asign.get(abs(l))
                if v is None:
                    libres.append(l)
                elif v == (l > 0):
                    satisfecha = True
                    break
            if satisfecha:
                continue
            if not libres:
                return False
            if len(libres) == 1:
                asign[abs(libres[0])] = libres[0] > 0
                cambio = True
    return True


def _dpll(clausulas, asign, nvars):
    if not _propagar(clausulas, asign):
        return None
    cuentas = {}
    for c in clausulas:
        if any(asign.get(abs(l)) == (l > 0) for l in c):
            continue
        for l in c:
            if abs(l) not in asign:
                cuentas[abs(l)] = cuentas.get(abs(l), 0) + 1
    if not cuentas:  # todas las cláusulas satisfechas
        for v in range(1, nvars + 1):
            asign.setdefault(v, False)
        return asign
    var = max(cuentas, key=cuentas.get)
    for valor in (False, True):  # primero False: tiende a dar mundos "mínimos"
        nueva = dict(asign)
        nueva[var] = valor
        r = _dpll(clausulas, nueva, nvars)
        if r is not None:
            return r
    return None


def resolver_sat(clausulas, nvars, supuestos=()):
    """DPLL con propagación unitaria. Devuelve una asignación completa {var: bool} o None."""
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    todas = [list(c) for c in clausulas] + [[l] for l in supuestos]
    return _dpll(todas, {}, nvars)


class MotorSAT:
    def __init__(self, formulas):
        self.cod = Codificador()
        for f in formulas:
            self.cod.afirmar(f)

    def sat(self, supuestos=(), extras=()):
        return resolver_sat(list(self.cod.clausulas) + [list(c) for c in extras],
                            self.cod.nvars, supuestos)

    def proyectar(self, asign):
        """Asignación solo sobre los átomos originales: {letra: bool}."""
        return {l: asign[v] for l, v in self.cod.var_atomo.items()}


def estado_atomos(motor, letras):
    """Para cada átomo: 'V' si es verdadero en TODOS los mundos posibles, 'F' si es falso en todos,
    '?' si depende del mundo."""
    estado = {}
    for l in letras:
        v = motor.cod.var_atomo.get(l)
        if v is None:
            estado[l] = "?"
            continue
        puede_v = motor.sat([v]) is not None
        puede_f = motor.sat([-v]) is not None
        estado[l] = "V" if (puede_v and not puede_f) else "F" if (puede_f and not puede_v) else "?"
    return estado


def mundos_ejemplo(motor, letras, limite=5):
    """Hasta `limite` mundos distintos (puede haber muchísimos más)."""
    mundos, bloqueos = [], []
    while len(mundos) < limite:
        asign = motor.sat(extras=bloqueos)
        if asign is None:
            break
        m = motor.proyectar(asign)
        mundos.append(m)
        bloqueos.append([(-v if m[l] else v) for l, v in motor.cod.var_atomo.items()])
    return mundos


def frase_verdaderas(significado, letras, valores):
    """Solo lista las proposiciones verdaderas del mundo."""
    ver = [significado[l][0].lower() + significado[l][1:] for l in letras if valores.get(l)]
    return "; ".join(ver) if ver else "ninguna proposición es verdadera"


def consultar(formulas_kb, hechos, pregunta=None):
    """Reglas + hechos (+ pregunta opcional), resuelto con el motor SAT.
    estado: 'ok' | 'inconsistente'
    veredicto (si hay pregunta): 'se_deduce' | 'se_refuta' | 'indeterminada'"""
    premisas = list(formulas_kb) + list(hechos)
    motor = MotorSAT(premisas)
    r = {"motor": motor, "premisas": premisas, "veredicto": None}
    if motor.sat() is None:
        r["estado"] = "inconsistente"
        return r
    r["estado"] = "ok"
    if pregunta is not None:
        lit = motor.cod.literal(pregunta)
        m_falsa = motor.sat([-lit])  # ¿existe un mundo donde la pregunta sea falsa?
        m_verdadera = motor.sat([lit])  # ¿existe un mundo donde sea verdadera?
        if m_falsa is None:
            r["veredicto"] = "se_deduce"
        elif m_verdadera is None:
            r["veredicto"] = "se_refuta"
        else:
            r["veredicto"] = "indeterminada"
            r["ej_verdadero"] = motor.proyectar(m_verdadera)
            r["ej_falso"] = motor.proyectar(m_falsa)
    return r


def _conjuncion_literales(f):
    """Si f es una conjunción de literales devuelve [(letra, bool), ...]; si no, None."""
    if f[0] == "atomo":
        return [(f[1], True)]
    if f[0] == "no" and f[1][0] == "atomo":
        return [(f[1][1], False)]
    if f[0] == "y":
        a, b = _conjuncion_literales(f[1]), _conjuncion_literales(f[2])
        if a is not None and b is not None:
            return a + b
    return None


def cadena_razonamiento(significado, formulas_kb, reglas_texto, hechos):
    """Explica paso a paso las deducciones obtenidas aplicando reglas directas
    (A → B, con A y B conjunciones de literales) a partir de los hechos."""
    conocido = hechos_literales(hechos)
    usadas, pasos, cambio = set(), [], True
    while cambio:
        cambio = False
        for i, f in enumerate(formulas_kb):
            if i in usadas or f[0] != "si":
                continue
            ant, cons = _conjuncion_literales(f[1]), _conjuncion_literales(f[2])
            if ant is None or cons is None:
                continue
            if all(conocido.get(l) == v for l, v in ant):
                usadas.add(i)
                nuevos = [(l, v) for l, v in cons if l not in conocido]
                if nuevos:
                    for l, v in nuevos:
                        conocido[l] = v
                    frases = [("" if v else "no ") + significado[l][0].lower() + significado[l][1:]
                              for l, v in nuevos]
                    pasos.append(f"**R{i + 1}** «{reglas_texto[i]}» ⇒ {'; '.join(frases)}")
                    cambio = True
    return pasos


def resumen_lineas(significado, estado, dados, letras):
    """Frases en español sobre lo que se deduce, se descarta o queda indeterminado."""
    def minus(t):
        return t[0].lower() + t[1:]

    ver = [minus(significado[l]) for l in letras if estado[l] == "V" and l not in dados]
    fal = [minus(significado[l]) for l in letras if estado[l] == "F" and l not in dados]
    ind = [minus(significado[l]) for l in letras if estado[l] == "?"]
    lineas = []
    if ver:
        lineas.append("✅ Se deduce que: " + "; ".join(ver) + ".")
    if fal:
        lineas.append("🚫 Se descarta que: " + "; ".join(fal) + ".")
    if ind:
        if len(ind) <= 8:
            lineas.append("❓ No se puede determinar: " + "; ".join(ind) + ".")
        else:
            lineas.append(f"❓ Quedan {len(ind)} proposiciones sin determinar (míralas en la tabla de abajo).")
    if not ver and not fal:
        lineas.insert(0, "Con esta información no se deduce nada nuevo.")
    return lineas


ETIQUETA_VEREDICTO = {
    "se_deduce": "Se deduce (verdadera)",
    "se_refuta": "Se refuta (falsa)",
    "indeterminada": "Indeterminada",
    "no_concluyente": "No concluyente",
}


# ----------------------------------------------------------------------------
# 3e. ENCADENAMIENTO HACIA ADELANTE Y HACIA ATRÁS
#     Cada regla se pasa a cláusulas (CNF): «A → B» da (¬a ∨ b), etc. Así el mismo motor cubre
#     modus ponens, modus tollens y reglas con ∧, ∨ y ↔. Un literal es (letra, valor): ('p', True) = p.
# ----------------------------------------------------------------------------
def _nnf(f, pos=True):
    """Forma normal negativa: solo ('lit', letra, valor), ('y', a, b) y ('o', a, b)."""
    t = f[0]
    if t == "atomo":
        return ("lit", f[1], pos)
    if t == "no":
        return _nnf(f[1], not pos)
    if t in ("y", "o"):
        a, b = _nnf(f[1], pos), _nnf(f[2], pos)
        return ((t if pos else ("o" if t == "y" else "y")), a, b)
    if t == "si":
        if pos:
            return ("o", _nnf(f[1], False), _nnf(f[2], True))
        return ("y", _nnf(f[1], True), _nnf(f[2], False))
    if pos:  # sii
        return ("y", _nnf(("si", f[1], f[2])), _nnf(("si", f[2], f[1])))
    return ("o", ("y", _nnf(f[1], True), _nnf(f[2], False)), ("y", _nnf(f[1], False), _nnf(f[2], True)))


def _cnf(n, limite=256):
    t = n[0]
    if t == "lit":
        return [frozenset([(n[1], n[2])])]
    a, b = _cnf(n[1], limite), _cnf(n[2], limite)
    if t == "y":
        return a + b
    if len(a) * len(b) > limite:
        raise ValueError("la regla es demasiado compleja para el encadenamiento")
    salida = {}
    for ca in a:
        for cb in b:
            c = ca | cb
            if not any((l, not v) in c for l, v in c):  # se descartan las tautologías
                salida[c] = True
    return list(salida)


def clausulas_de(f):
    return _cnf(_nnf(f))


def _lits_nnf(n):
    if n[0] == "lit":
        return {(n[1], n[2])}
    return _lits_nnf(n[1]) | _lits_nnf(n[2])


def tipo_inferencia(f, lit):
    if f[0] == "si":
        return "modus ponens" if lit in _lits_nnf(_nnf(f[2])) else "modus tollens"
    return "regla"


def _minus(t):
    return t[0].lower() + t[1:]


def _frase(sig, l, v):
    return _minus(sig[l]) if v else "no " + _minus(sig[l])


def _vf(v):
    return "V" if v else "F"


def _et_voz(et):
    return ("hecho " if et.startswith("H") else "regla ") + et[1:]


def _y(frases):
    if len(frases) <= 1:
        return "".join(frases)
    return ", ".join(frases[:-1]) + " y " + frases[-1]


def texto_nnf(n, sig):
    if n[0] == "lit":
        return _frase(sig, n[1], n[2])
    return "(" + texto_nnf(n[1], sig) + (" y " if n[0] == "y" else " o ") + texto_nnf(n[2], sig) + ")"


def preparar_reglas(reglas):
    """reglas: [(etiqueta, texto, fórmula)] -> lista de dicts con sus cláusulas."""
    prep = []
    for et, texto, f in reglas:
        try:
            cl, error = clausulas_de(f), None
        except ValueError as e:
            cl, error = [], str(e)
        prep.append({"et": et, "texto": texto, "f": f, "cl": cl, "error": error})
    return prep


# --- hacia ADELANTE ---------------------------------------------------------
def encadenar_adelante(prep):
    """De los hechos a las conclusiones. Cada evento: qué regla se dispara, por qué y qué concluye."""
    conocido, eventos, conflicto = {}, [], None

    def anotar(ronda, r, tipo, premisas, concluye, inf=""):
        eventos.append({"paso": len(eventos) + 1, "ronda": ronda, "et": r["et"], "texto": r["texto"],
                        "tipo": tipo, "inf": inf, "premisas": premisas, "concluye": concluye})

    for r in prep:  # ronda 0: los hechos (cláusulas de un solo literal)
        for c in r["cl"]:
            if len(c) == 1:
                (l, v), = c
                if l in conocido:
                    if conocido[l] != v and conflicto is None:
                        conflicto = {"et": r["et"], "texto": r["texto"], "motivo": "hechos contradictorios", "atomo": l}
                    continue
                conocido[l] = v
                anotar(0, r, "hecho", [], (l, v))

    ronda, cambio = 0, conflicto is None
    while cambio:
        cambio, ronda = False, ronda + 1
        for r in prep:
            for c in r["cl"]:
                if len(c) == 1 or any(conocido.get(l) == v for l, v in c):
                    continue  # es un hecho o ya está satisfecha
                libres = [(l, v) for l, v in c if l not in conocido]
                if not libres:
                    conflicto = {"et": r["et"], "texto": r["texto"], "motivo": "regla violada", "atomo": None}
                    break
                if len(libres) == 1:
                    (l, v), = libres
                    premisas = sorted((a, not s) for a, s in c if a in conocido)
                    conocido[l] = v
                    anotar(ronda, r, "dispara", premisas, (l, v), tipo_inferencia(r["f"], (l, v)))
                    cambio = True
            if conflicto:
                break
        if conflicto:
            break

    pendientes, vistos = [], set()
    for r in prep:
        for c in r["cl"]:
            if len(c) > 1 and not any(conocido.get(l) == v for l, v in c):
                libres = tuple(sorted((l, v) for l, v in c if l not in conocido))
                if len(libres) >= 2 and (r["et"], libres) not in vistos:
                    vistos.add((r["et"], libres))
                    pendientes.append({"et": r["et"], "texto": r["texto"], "faltan": libres})
    return {"eventos": eventos, "conocido": conocido, "conflicto": conflicto, "pendientes": pendientes}


def lineas_adelante(res, sig):
    """Markdown con el orden en que se dispara cada regla."""
    out, ronda_ant = [], None
    for e in res["eventos"]:
        if e["ronda"] != ronda_ant:
            ronda_ant = e["ronda"]
            out.append("\n**Datos iniciales (hechos)**\n" if ronda_ant == 0 else f"\n**Ronda {ronda_ant}**\n")
        l, v = e["concluye"]
        if e["tipo"] == "hecho":
            out.append(f"- **{e['paso']}.** {e['et']} «{e['texto']}» es un hecho → `{l} = {_vf(v)}`")
        else:
            prem = " y ".join(f"`{a} es {_vf(x)}`" for a, x in e["premisas"])
            pal = _y([_frase(sig, a, x) for a, x in e["premisas"]])
            out.append(f"- **{e['paso']}.** **{e['et']}** se dispara porque {prem} → `{l} = {_vf(v)}`  \n"
                       f"  _{e['inf']} · «{e['texto']}» — como {pal}, se concluye que {_frase(sig, l, v)}._")
    return out


def texto_voz_adelante(res, sig):
    if res["conflicto"]:
        c = res["conflicto"]
        return f"Hay una contradicción en la {_et_voz(c['et'])}: {c['motivo']}."
    hechos = [e for e in res["eventos"] if e["tipo"] == "hecho"]
    disp = [e for e in res["eventos"] if e["tipo"] == "dispara"]
    partes = []
    if hechos:
        partes.append("Datos iniciales: " + "; ".join(_frase(sig, *e["concluye"]) for e in hechos[:6]) + ".")
    for e in disp[:8]:
        pal = _y([_frase(sig, a, x) for a, x in e["premisas"]])
        partes.append(f"Paso {e['paso']}: la {_et_voz(e['et'])} se dispara porque {pal}, "
                      f"y se concluye que {_frase(sig, *e['concluye'])}.")
    if len(disp) > 8:
        partes.append(f"Y {len(disp) - 8} reglas más.")
    if not disp:
        partes.append("Con estos datos no se dispara ninguna regla.")
    return " ".join(partes)


# --- hacia ATRÁS ------------------------------------------------------------
class _Atras:
    """Demuestra una meta buscando reglas que la concluyan y, recursivamente, sus submetas.
    Para probar el literal L se usa una cláusula que lo contenga: hay que probar la negación de los demás."""

    def __init__(self, prep, limite=20000):
        self.hechos, self.indice, self.memo = {}, {}, {}
        self.pasos, self.limite = 0, limite
        for r in prep:
            for c in r["cl"]:
                if len(c) == 1:
                    self.hechos.setdefault(next(iter(c)), r["et"])
                else:
                    for lit in c:
                        self.indice.setdefault(lit, []).append((r, c))

    def lit(self, lit, pila=frozenset()):
        self.pasos += 1
        if self.pasos > self.limite:
            return {"ok": False, "lit": lit, "via": "limite"}
        if lit in self.hechos:
            return {"ok": True, "lit": lit, "via": "hecho", "et": self.hechos[lit]}
        contrario = (lit[0], not lit[1])
        if contrario in self.hechos:
            return {"ok": False, "lit": lit, "via": "contradice", "et": self.hechos[contrario]}
        if lit in self.memo:
            return self.memo[lit]
        if lit in pila:
            return {"ok": False, "lit": lit, "via": "ciclo"}
        intentos = []
        for r, c in self.indice.get(lit, []):
            hijos, ok = [], True
            for otro in c:
                if otro == lit:
                    continue
                sub = self.lit((otro[0], not otro[1]), pila | {lit})
                hijos.append(sub)
                if not sub["ok"]:
                    ok = False
                    break
            inf = tipo_inferencia(r["f"], lit)
            if ok:
                nodo = {"ok": True, "lit": lit, "via": "regla", "et": r["et"], "texto": r["texto"],
                        "inf": inf, "hijos": hijos}
                self.memo[lit] = nodo
                return nodo
            intentos.append({"et": r["et"], "texto": r["texto"], "inf": inf, "hijos": hijos})
        return {"ok": False, "lit": lit, "via": "intentos" if intentos else "sin_regla", "intentos": intentos}

    def meta(self, n, sig):
        if n[0] == "lit":
            return self.lit((n[1], n[2]))
        texto = texto_nnf(n, sig)
        izq = self.meta(n[1], sig)
        if n[0] == "y":
            if not izq["ok"]:
                return {"ok": False, "via": "y", "texto": texto, "hijos": [izq]}
            der = self.meta(n[2], sig)
            return {"ok": der["ok"], "via": "y", "texto": texto, "hijos": [izq, der]}
        if izq["ok"]:
            return {"ok": True, "via": "o", "texto": texto, "hijos": [izq]}
        der = self.meta(n[2], sig)
        return {"ok": der["ok"], "via": "o", "texto": texto, "hijos": [izq, der]}


def _hojas_sin_regla(nodo, salida):
    if nodo.get("via") == "sin_regla":
        salida.add(nodo["lit"][0])
    for h in nodo.get("hijos", []):
        _hojas_sin_regla(h, salida)
    for i in nodo.get("intentos", []):
        for h in i["hijos"]:
            _hojas_sin_regla(h, salida)
    return salida


def resolver_meta(prep, meta_f, sig, formulas_sat):
    """Intenta demostrar la meta; si no puede, prueba lo contrario y, por último, consulta al motor SAT."""
    arbol = _Atras(prep).meta(_nnf(meta_f), sig)
    r = {"arbol": arbol, "veredicto": "demostrada" if arbol["ok"] else None}
    if arbol["ok"]:
        return r
    contra = _Atras(prep).meta(_nnf(meta_f, False), sig)
    if contra["ok"]:
        r.update(veredicto="refutada", arbol_contra=contra)
        return r
    sat = consultar(formulas_sat, [], meta_f)
    if sat["estado"] == "inconsistente":
        r["veredicto"] = "inconsistente"
    elif sat["veredicto"] == "se_deduce":
        r["veredicto"] = "por_casos"
    elif sat["veredicto"] == "se_refuta":
        r["veredicto"] = "refutada_casos"
    else:
        r["veredicto"] = "indeterminada"
        r["faltan"] = sorted(_hojas_sin_regla(arbol, set()))
    return r


def lineas_arbol(nodo, sig, nivel=0):
    """Markdown anidado con la cadena de reglas y submetas."""
    sangria = "    " * nivel + "- "
    icono = "✅" if nodo["ok"] else "❌"
    via = nodo["via"]
    if via in ("y", "o"):
        cab = "hay que demostrar las dos partes:" if via == "y" else "basta demostrar una de las partes:"
        out = [f"{sangria}{icono} **{nodo['texto']}** — {cab}"]
        for h in nodo["hijos"]:
            out += lineas_arbol(h, sig, nivel + 1)
        return out
    l, v = nodo["lit"]
    base = f"{sangria}{icono} **{_frase(sig, l, v)}** (`{l} = {_vf(v)}`)"
    if via == "hecho":
        return [base + f" — es un hecho ({nodo['et']})"]
    if via == "regla":
        out = [base + f" — se concluye con **{nodo['et']}** «{nodo['texto']}» ({nodo['inf']}); hay que demostrar:"]
        for h in nodo["hijos"]:
            out += lineas_arbol(h, sig, nivel + 1)
        return out
    avisos = {"contradice": f" — pero {nodo.get('et', '')} afirma lo contrario",
              "ciclo": " — razonamiento circular (se descarta esta vía)",
              "sin_regla": " — no hay hecho ni regla que lo concluya",
              "limite": " — la búsqueda es demasiado larga"}
    if via in avisos:
        return [base + avisos[via]]
    out = [base + " — se intentó con:"]
    for i in nodo["intentos"]:
        out.append("    " * (nivel + 1) + f"- **{i['et']}** «{i['texto']}» ({i['inf']}):")
        for h in i["hijos"]:
            out += lineas_arbol(h, sig, nivel + 2)
    return out


def explicar_demostracion(nodo, sig, prof=0):
    """Frase en español (para leer en voz alta) que resume la demostración."""
    via = nodo["via"]
    if via in ("y", "o"):
        union = " y además " if via == "y" else " o bien "
        return union.join(explicar_demostracion(h, sig, prof) for h in nodo["hijos"] if h["ok"])
    l, v = nodo["lit"]
    if via == "hecho":
        return f"es un hecho que {_frase(sig, l, v)}"
    if via == "regla":
        inicio = "Se concluye" if prof == 0 else _frase(sig, l, v)
        txt = f"{inicio}, por la {_et_voz(nodo['et'])}, que dice: {nodo['texto']}"
        if nodo["hijos"] and prof < 2:
            txt += ", porque " + "; ".join(explicar_demostracion(h, sig, prof + 1) for h in nodo["hijos"])
        return txt
    return _frase(sig, l, v)


def resumen_meta(res, sig, meta_f):
    """(nivel, texto en pantalla, texto para voz). nivel: ok | error | info"""
    t = texto_nnf(_nnf(meta_f), sig)
    tn = texto_nnf(_nnf(meta_f, False), sig)
    v = res["veredicto"]
    if v == "demostrada":
        return ("ok", f"✅ **Sí, se puede demostrar** que {t}.",
                f"Sí, se puede demostrar que {t}. " + explicar_demostracion(res["arbol"], sig) + ".")
    if v == "refutada":
        return ("error", f"🚫 **No.** Se puede demostrar lo contrario: {tn}.",
                f"No. Se puede demostrar lo contrario, que {tn}. " + explicar_demostracion(res["arbol_contra"], sig) + ".")
    if v == "por_casos":
        return ("info", f"🔎 No sale por encadenamiento directo, pero **sí se deduce** que {t} "
                        "(requiere razonamiento por casos). Mira el árbol de refutación en «Preguntas».",
                f"No se pudo por encadenamiento directo, pero sí se deduce que {t}, razonando por casos.")
    if v == "refutada_casos":
        return ("error", f"🚫 **No.** Es falso que {t} (se refuta razonando por casos).",
                f"No. Es falso que {t}.")
    if v == "inconsistente":
        return ("error", "Las reglas y los hechos se contradicen: no se puede demostrar nada con sentido.",
                "Las reglas y los hechos se contradicen.")
    faltan = [sig[l][0].lower() + sig[l][1:] for l in res.get("faltan", [])]
    extra = (" Faltaría saber: " + "; ".join(faltan) + ".") if faltan else ""
    return ("info", f"❓ **No se puede demostrar** que {t} con los datos actuales, ni tampoco refutarlo.{extra}",
            f"No se puede demostrar que {t} con los datos actuales, ni refutarlo.{extra}")


# ----------------------------------------------------------------------------
# 3d. PERSISTENCIA (SQLite)
# ----------------------------------------------------------------------------
RUTA_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tablero_semantico.db")


def _conectar():
    conn = sqlite3.connect(RUTA_DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _ahora():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def iniciar_db():
    with closing(_conectar()) as c, c:
        c.executescript("""
            CREATE TABLE IF NOT EXISTS bases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nombre TEXT UNIQUE NOT NULL,
                reglas TEXT NOT NULL,
                resultado TEXT,
                creado TEXT NOT NULL,
                actualizado TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS consultas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                base_id INTEGER NOT NULL REFERENCES bases(id) ON DELETE CASCADE,
                hechos TEXT,
                pregunta TEXT,
                veredicto TEXT,
                respuesta TEXT,
                fecha TEXT NOT NULL
            );
        """)


def guardar_base(nombre, reglas, resultado):
    """Crea la base o la actualiza si ya existe una con ese nombre. Devuelve su id."""
    ahora = _ahora()
    with closing(_conectar()) as c, c:
        c.execute(
            "INSERT INTO bases (nombre, reglas, resultado, creado, actualizado) VALUES (?,?,?,?,?) "
            "ON CONFLICT(nombre) DO UPDATE SET reglas=excluded.reglas, resultado=excluded.resultado, "
            "actualizado=excluded.actualizado",
            (nombre, reglas, json.dumps(resultado, ensure_ascii=False), ahora, ahora))
        return c.execute("SELECT id FROM bases WHERE nombre=?", (nombre,)).fetchone()["id"]


def listar_bases():
    with closing(_conectar()) as c:
        return c.execute("SELECT id, nombre, actualizado FROM bases ORDER BY actualizado DESC").fetchall()


def cargar_base(base_id):
    with closing(_conectar()) as c:
        return c.execute("SELECT * FROM bases WHERE id=?", (base_id,)).fetchone()


def borrar_base(base_id):
    with closing(_conectar()) as c, c:
        c.execute("DELETE FROM bases WHERE id=?", (base_id,))


def guardar_consulta(base_id, hechos, pregunta, veredicto, respuesta):
    with closing(_conectar()) as c, c:
        c.execute("INSERT INTO consultas (base_id, hechos, pregunta, veredicto, respuesta, fecha) "
                  "VALUES (?,?,?,?,?,?)", (base_id, hechos, pregunta, veredicto, respuesta, _ahora()))


def listar_consultas(base_id):
    with closing(_conectar()) as c:
        return c.execute("SELECT fecha, hechos, pregunta, veredicto, respuesta FROM consultas "
                         "WHERE base_id=? ORDER BY id DESC", (base_id,)).fetchall()


# ----------------------------------------------------------------------------
# 4. VISUALIZACIÓN CON PLOTLY
# ----------------------------------------------------------------------------
VERDE, ROJO, GRIS, AZUL = "#2e7d32", "#c62828", "#78909c", "#1565c0"


def _posiciones(tablero):
    """Coordenadas (x, y) de cada nodo: hojas equiespaciadas, padres centrados sobre sus hijos."""
    pos = {}
    contador = [0]

    def colocar(nodo, nivel):
        if not nodo.hijos:
            x = contador[0]
            contador[0] += 1
        else:
            xs = [colocar(h, nivel + 1) for h in nodo.hijos]
            x = sum(xs) / len(xs)
        pos[nodo.idx] = (x, -nivel)
        return x

    sys.setrecursionlimit(max(sys.getrecursionlimit(), 5000))
    colocar(tablero.raiz, 0)
    n_hojas = max(contador[0], 1)
    nivel_max = max(-y for _, y in pos.values())
    return pos, n_hojas, nivel_max


def _texto_nodo(n):
    t = (n.etiqueta + ": " if n.etiqueta else "") + a_texto(n.formula)
    if n.aplicada is not None:
        t += f"  ✓{n.aplicada}"
    return t


def imagen_arbol(tablero, ancho_rama=190, alto_nivel=62, formato="png", significado=None):
    """Dibuja el tablero con matplotlib y devuelve los bytes de la imagen (png, svg o pdf).
    Si se pasa `significado` ({letra: texto}), añade al pie la clave de átomos (p = ..., q = ...).
    Requiere: python -m pip install matplotlib"""
    import io
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    pos, n_hojas, nivel_max = _posiciones(tablero)
    largo_derivados = max([len(_texto_nodo(n)) for n in tablero.nodos if not n.etiqueta] or [10])
    largo_total = max(len(_texto_nodo(n)) for n in tablero.nodos)
    sep = max(ancho_rama / 100, 0.075 * largo_derivados)  # pulgadas por rama
    ancho = max(8.0, n_hojas * sep + 1.5, 0.075 * largo_total + 1.5)
    alto_arbol = max(4.0, (nivel_max + 2.4) * alto_nivel / 100)

    # clave de átomos al pie (en columnas)
    claves = [f"{l} = {t}" for l, t in (significado or {}).items()]
    n_col = max(1, min(4, int((ancho - 0.4) // 5.0)))  # columnas de ~5 pulgadas
    filas = -(-len(claves) // n_col) if claves else 0
    alto_clave = (0.28 * filas + 0.5) if claves else 0.0
    alto = alto_arbol + alto_clave
    dpi = max(20, min(150, (60e6 / (ancho * alto)) ** 0.5))  # límite de ~60 millones de píxeles

    fig = plt.figure(figsize=(ancho, alto), facecolor="white")
    base = alto_clave / alto
    ax = fig.add_axes([0.005, base + 0.005, 0.99, 1 - base - 0.01])
    ax.set_xlim(-0.7, n_hojas - 0.3)
    ax.set_ylim(-(nivel_max + 1.5), 0.6)
    ax.axis("off")

    for n in tablero.nodos:
        for h in n.hijos:
            ax.plot([pos[n.idx][0], pos[h.idx][0]], [pos[n.idx][1], pos[h.idx][1]],
                    color=GRIS, lw=1.2, zorder=1)
    for n in tablero.nodos:
        x, y = pos[n.idx]
        if n.hijos:
            fondo, borde = ("#e3f2fd" if n.etiqueta else "#f5f5f5"), (AZUL if n.etiqueta else GRIS)
        elif n.cerrada:
            fondo, borde = "#ffebee", ROJO
        else:
            fondo, borde = "#e8f5e9", VERDE
        ax.text(x, y, _texto_nodo(n), ha="center", va="center", fontsize=9, color="#111111", zorder=3,
                bbox=dict(boxstyle="round,pad=0.35", fc=fondo, ec=borde, lw=1.3))
        if not n.hijos:
            if n.cerrada:
                marca, color = f"✕ ({n.contradiccion} y ¬{n.contradiccion})", ROJO
            else:
                marca, color = "● abierta", VERDE
            ax.text(x, y - 0.5, marca, ha="center", va="center", fontsize=9, fontweight="bold",
                    color=color, zorder=3)
    ax.legend(handles=[Patch(fc="#e3f2fd", ec=AZUL, label="fórmula / regla"),
                       Patch(fc="#e8f5e9", ec=VERDE, label="rama abierta"),
                       Patch(fc="#ffebee", ec=ROJO, label="rama cerrada ✕")],
              loc="lower left", ncol=3, frameon=False, fontsize=9)

    if claves:
        fig.text(0.01, alto_clave / alto - 0.1 / alto, "Clave de proposiciones:", fontsize=10,
                 fontweight="bold", va="top", ha="left")
        for i, texto in enumerate(claves):
            col, fila = i // filas, i % filas
            fig.text((0.2 + col * 5.0) / ancho, (alto_clave - 0.1 - 0.28 * (fila + 1)) / alto + 0.04 / alto,
                     texto, fontsize=9, va="top", ha="left")

    buf = io.BytesIO()
    fig.savefig(buf, format=formato, dpi=dpi, facecolor="white")
    plt.close(fig)
    return buf.getvalue()


def figura_arbol(tablero, ancho_rama=190, alto_nivel=62):
    raiz = tablero.raiz
    pos, n_hojas, nivel_max = _posiciones(tablero)

    # aristas
    ex, ey = [], []
    for n in tablero.nodos:
        for h in n.hijos:
            ex += [pos[n.idx][0], pos[h.idx][0], None]
            ey += [pos[n.idx][1], pos[h.idx][1], None]

    fig = go.Figure()
    fig.add_trace(go.Scatter(x=ex, y=ey, mode="lines", line=dict(color=GRIS, width=1.5),
                             hoverinfo="skip", showlegend=False))

    anotaciones = []
    for n in tablero.nodos:
        x, y = pos[n.idx]
        texto = (n.etiqueta + ": " if n.etiqueta else "") + a_texto(n.formula)
        if n.aplicada is not None:
            texto += f"  ✓{n.aplicada}"
        if n.hijos:
            fondo, borde = ("#e3f2fd" if n.etiqueta else "#f5f5f5"), (AZUL if n.etiqueta else GRIS)
        elif n.cerrada:
            fondo, borde = "#ffebee", ROJO
        else:
            fondo, borde = "#e8f5e9", VERDE
        anotaciones.append(dict(x=x, y=y, text=texto, showarrow=False, bgcolor=fondo,
                                bordercolor=borde, borderwidth=1.5, borderpad=4,
                                font=dict(size=12, color="#111111")))
        if not n.hijos:
            if n.cerrada:
                marca, color = f"✕ ({n.contradiccion} y ¬{n.contradiccion})", ROJO
            else:
                marca, color = "● abierta", VERDE
            anotaciones.append(dict(x=x, y=y - 0.62, text=f"<b>{marca}</b>", showarrow=False,
                                    font=dict(size=12, color=color)))

    # leyenda
    for nombre, color in (("fórmula / regla", AZUL), ("rama abierta", VERDE), ("rama cerrada ✕", ROJO)):
        fig.add_trace(go.Scatter(x=[None], y=[None], mode="markers", name=nombre,
                                 marker=dict(size=11, color=color, symbol="square")))

    fig.update_layout(
        annotations=anotaciones,
        width=max(900, int(n_hojas * ancho_rama + 120)),
        height=int((nivel_max + 2.4) * alto_nivel),
        margin=dict(l=10, r=10, t=10, b=10),
        xaxis=dict(visible=False, range=[-0.7, n_hojas - 0.3]),
        yaxis=dict(visible=False, range=[-(nivel_max + 1.5), 0.6]),
        plot_bgcolor="white", paper_bgcolor="white",
        legend=dict(orientation="h", y=1.0, x=0),
    )
    return fig


# Contador de identificadores únicos
_contador_graficas = itertools.count(1)


def mostrar_figura(fig):
    """Visualiza un árbol semántico con identificador único."""

    clave_unica = f"arbol_semantico_{next(_contador_graficas)}"

    st.plotly_chart(
        fig,
        width="content",
        key=clave_unica
    )

def bloque_imagen(tablero, ancho_rama, alto_nivel, clave, significado=None):
    """Botón para generar el árbol como imagen (PNG y SVG) y poder descargarla."""
    firma = (hash(tuple((n.idx, n.formula, n.cerrada) for n in tablero.nodos)), ancho_rama, alto_nivel)
    if st.button("🖼️ Generar imagen del árbol (PNG / SVG)", key=f"gen_{clave}"):
        try:
            with st.spinner("Dibujando el árbol..."):
                png = imagen_arbol(tablero, ancho_rama, alto_nivel, "png", significado)
                svg = imagen_arbol(tablero, ancho_rama, alto_nivel, "svg", significado)
            st.session_state[f"img_{clave}"] = (firma, png, svg)
        except ImportError:
            st.warning("Falta matplotlib. Ejecuta «python -m pip install matplotlib» y reinicia Streamlit.")
            return
    guardada = st.session_state.get(f"img_{clave}")
    if not guardada:
        return
    if guardada[0] != firma:
        st.caption("La imagen generada corresponde a otra versión del árbol; vuelve a generarla.")
        return
    st.image(guardada[1])
    c1, c2 = st.columns(2)
    with c1:
        st.download_button("⬇️ Descargar PNG (para subir al examen)", guardada[1],
                           file_name="arbol_semantico.png", mime="image/png", key=f"dpng_{clave}")
    with c2:
        st.download_button("⬇️ Descargar SVG (vectorial, se puede ampliar)", guardada[2],
                           file_name="arbol_semantico.svg", mime="image/svg+xml", key=f"dsvg_{clave}")


# ----------------------------------------------------------------------------
# 4b. VOZ: reconocimiento y síntesis con la Web Speech API del navegador (Chrome / Edge).
#     No necesita PyAudio ni pyttsx3: el micrófono y el altavoz son los del navegador.
# ----------------------------------------------------------------------------
HTML_VOZ = r"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
 body{font-family:system-ui,Segoe UI,sans-serif;margin:0;padding:2px;color:#222}
 .fila{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:6px}
 button{padding:8px 14px;border-radius:8px;border:1px solid #888;background:#f5f5f5;cursor:pointer;font-size:15px}
 button.rec{background:#ffcdd2;border-color:#c62828}
 #estado{font-size:14px;margin:4px 0}
 #oido{font-size:14px;color:#1565c0;min-height:18px}
</style></head><body>
<div class="fila">
  <button id="mic">🎤 Hablar</button>
  <button id="leer">🔊 Repetir respuesta</button>
  <button id="callar">🔇 Callar</button>
</div>
<div id="estado">Pulsa «Hablar» y di tu frase.</div>
<div id="oido"></div>
<script>
(function(){
  var envia=function(tipo,datos){window.parent.postMessage(Object.assign({isStreamlitMessage:true,type:tipo},datos),"*");};
  var alto=function(){envia("streamlit:setFrameHeight",{height:document.body.scrollHeight+8});};
  var $=function(id){return document.getElementById(id);};
  var idioma="es-MX", textoRespuesta="", idHablado=null, rec=null, escuchando=false;
  var SR=window.SpeechRecognition||window.webkitSpeechRecognition;
  function hablar(t){
    if(!t||!window.speechSynthesis){return;}
    speechSynthesis.cancel();
    var u=new SpeechSynthesisUtterance(t);
    u.lang=idioma; u.rate=1.0;
    var base=idioma.slice(0,2).toLowerCase();
    var voces=speechSynthesis.getVoices().filter(function(v){return v.lang&&v.lang.toLowerCase().indexOf(base)===0;});
    var pref=voces.filter(function(v){return v.lang.toLowerCase()===idioma.toLowerCase();})[0]||voces[0];
    if(pref){u.voice=pref;}
    speechSynthesis.speak(u);
  }
  function escuchar(){
    if(!SR){$("estado").textContent="Este navegador no tiene reconocimiento de voz. Usa Chrome o Edge.";return;}
    if(escuchando){rec.stop();return;}
    if(window.speechSynthesis){speechSynthesis.cancel();}
    rec=new SR(); rec.lang=idioma; rec.interimResults=true; rec.continuous=false; rec.maxAlternatives=1;
    var final="";
    rec.onstart=function(){escuchando=true;$("mic").classList.add("rec");$("mic").textContent="⏹ Escuchando… (pulsa para parar)";$("estado").textContent="Te escucho…";$("oido").textContent="";};
    rec.onresult=function(e){var parcial="";for(var i=e.resultIndex;i<e.results.length;i++){var t=e.results[i][0].transcript;if(e.results[i].isFinal){final+=t;}else{parcial+=t;}}$("oido").textContent="🗣️ "+(final+parcial);};
    rec.onerror=function(e){$("estado").textContent="Error de voz: "+e.error+(e.error==="not-allowed"?" (permite el micrófono en el navegador)":"");};
    rec.onend=function(){
      escuchando=false;$("mic").classList.remove("rec");$("mic").textContent="🎤 Hablar";
      var t=final.trim();
      if(t){$("estado").textContent="Procesando…";envia("streamlit:setComponentValue",{value:{id:Date.now(),texto:t},dataType:"json"});}
      else if($("estado").textContent==="Te escucho…"){$("estado").textContent="No se escuchó nada. Intenta de nuevo.";}
      alto();
    };
    rec.start();
  }
  $("mic").onclick=escuchar;
  $("leer").onclick=function(){hablar(textoRespuesta);};
  $("callar").onclick=function(){if(window.speechSynthesis){speechSynthesis.cancel();}};
  window.addEventListener("message",function(ev){
    if(!ev.data||ev.data.type!=="streamlit:render"){return;}
    var a=ev.data.args||{};
    if(a.idioma){idioma=a.idioma;}
    var r=a.respuesta;
    if(r&&r.id!==idHablado){
      idHablado=r.id; textoRespuesta=r.texto||"";
      $("estado").textContent="🤖 "+textoRespuesta;
      if(a.hablar!==false){hablar(textoRespuesta);}
    }
    alto();
  });
  envia("streamlit:componentReady",{apiVersion:1});
  alto();
})();
</script></body></html>"""


@st.cache_resource(show_spinner=False)
def _componente_voz():
    """Registra el componente (escribe voz_componente/index.html junto a este script)."""
    carpeta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voz_componente")
    os.makedirs(carpeta, exist_ok=True)
    archivo = os.path.join(carpeta, "index.html")
    actual = None
    if os.path.exists(archivo):
        with open(archivo, encoding="utf-8") as f:
            actual = f.read()
    if actual != HTML_VOZ:
        with open(archivo, "w", encoding="utf-8") as f:
            f.write(HTML_VOZ)
    return components.declare_component("voz_semantica", path=carpeta)


def texto_para_voz(texto):
    """Quita marcas de markdown y emojis para que el sintetizador no los lea."""
    texto = re.sub(r"[*`_#>]|[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]", "", texto)
    return re.sub(r"\s+", " ", texto).strip()


def boton_voz(texto, etiqueta="🔊 Leer en voz alta"):
    """Botón que lee `texto` con la voz del navegador (funciona sin micrófono)."""
    idioma = st.session_state.get("voz_idioma", "es-MX")
    datos = json.dumps({"t": texto_para_voz(texto), "l": idioma}).replace("</", "<\\/")
    html = ("<button id='b' style='padding:6px 12px;border-radius:8px;border:1px solid #888;background:#f5f5f5;"
            "cursor:pointer;font-size:14px'>__ETIQUETA__</button> "
            "<button id='c' style='padding:6px 12px;border-radius:8px;border:1px solid #888;background:#f5f5f5;"
            "cursor:pointer;font-size:14px'>🔇</button>"
            "<script>var d=__DATOS__;"
            "document.getElementById('b').onclick=function(){speechSynthesis.cancel();"
            "var u=new SpeechSynthesisUtterance(d.t);u.lang=d.l;speechSynthesis.speak(u);};"
            "document.getElementById('c').onclick=function(){speechSynthesis.cancel();};</script>")
    components.html(html.replace("__ETIQUETA__", etiqueta).replace("__DATOS__", datos), height=46)


# --- intérprete de comandos hablados ----------------------------------------
MODOS_VOZ = ["Automático", "Regla", "Hecho", "Pregunta", "Meta (hacia atrás)"]
_ACCION_DE_MODO = {"Regla": "regla", "Hecho": "hecho", "Pregunta": "pregunta", "Meta (hacia atrás)": "meta"}
_PALABRA_DE_ACCION = {"regla": "regla", "hecho": "hecho", "pregunta": "pregunta", "meta": r"(?:meta|demuestra(?:me)?)"}
_PAT_VOZ = [
    ("leer_reglas", r"^(?:lee|leer|di|dime|repite)\s+(?:me\s+)?(?:las\s+)?reglas\b"),
    ("borrar_hechos", r"^(?:borra|borrar|elimina|limpia|limpiar)\s+(?:todos\s+)?(?:los\s+)?hechos\b"),
    ("adelante", r"^(?:deduce|deducir|infiere|inferir|que\s+se\s+(?:deduce|concluye)|que\s+concluyes|"
                 r"encadenamiento(?:\s+hacia)?\s+adelante)\b"),
    ("regla", r"^(?:(?:agrega|agregar|anade|anadir|nueva)\s+)?(?:la\s+)?regla\s*[:,]?\s+(.+)$"),
    ("hecho", r"^(?:(?:agrega|agregar|anade|anadir|nuevo)\s+)?(?:el\s+)?hecho\s*[:,]?\s+(.+)$"),
    ("pregunta", r"^pregunta\s*[:,]?\s+(.+)$"),
    ("pregunta", r"^(?:es\s+)?(?:cierto|verdad)\s+que\s+(.+)$"),
    ("meta", r"^(?:meta|demuestra(?:me)?|demostrar|prueba(?:me)?|puedes\s+demostrar)\s*(?:que)?\s*[:,]?\s+(.+)$"),
]


def interpretar_voz(texto, modo="Automático"):
    """Devuelve (acción, argumento). Acciones: regla, hecho, pregunta, meta, adelante, borrar_hechos,
    leer_reglas, desconocido. El argumento conserva el texto original (con acentos)."""
    t = texto.strip().strip("¿?¡!.,;: ")
    plano = sin_acentos(t).lower()  # misma longitud que t
    if modo in _ACCION_DE_MODO:
        accion = _ACCION_DE_MODO[modo]
        m = re.match(rf"^{_PALABRA_DE_ACCION[accion]}\s*[:,]?\s+(.+)$", plano)
        return accion, (t[m.start(1):] if m else t)
    for accion, patron in _PAT_VOZ:
        m = re.match(patron, plano)
        if m:
            return accion, (t[m.start(1):] if m.groups() else "")
    return "desconocido", t


def aplicar_comando_voz():
    """Se ejecuta al INICIO de cada ejecución, antes de crear los widgets, para poder modificar su estado."""
    cmd = st.session_state.pop("cmd_voz", None)
    if not cmd:
        return
    accion, arg, dicho = cmd
    post = {"accion": accion, "arg": arg, "dicho": dicho}
    texto = st.session_state.get("texto_reglas", "")
    atomos = TablaAtomos()
    try:
        for r in separar_reglas(texto):
            analizar(r, atomos)
    except ValueError:
        atomos = None
    if accion == "regla":
        try:
            analizar(arg, TablaAtomos())
            st.session_state["texto_reglas"] = (texto.rstrip("\n") + "\n" if texto.strip() else "") + arg.strip()
        except ValueError as e:
            post["error"] = f"No pude entender esa regla. {e}"
    elif accion == "hecho":
        try:
            if atomos is None:
                raise ValueError("Primero corrige las reglas.")
            _, nuevos = analizar_existentes([arg], atomos)
            if nuevos:
                post["error"] = "Ese hecho no coincide con ninguna proposición de las reglas."
            else:
                previo = st.session_state.get("hechos_texto", "")
                st.session_state["hechos_texto"] = (previo.rstrip("\n") + "\n" if previo.strip() else "") + arg.strip()
        except ValueError as e:
            post["error"] = f"No pude entender ese hecho. {e}"
    elif accion == "pregunta":
        st.session_state["pregunta_txt"] = arg
    elif accion == "meta":
        st.session_state["meta_txt"] = arg
    elif accion == "borrar_hechos":
        st.session_state["hechos_texto"] = ""
        for k in list(st.session_state.keys()):
            if str(k).startswith(("hv_", "hf_")):
                st.session_state[k] = []
    st.session_state["voz_post"] = post


def responder_voz(post, pag):
    """Texto de la respuesta del sistema a un comando (ya con las reglas y hechos actualizados)."""
    a = post["accion"]
    if post.get("error"):
        return post["error"]
    if a == "desconocido":
        return ("No entendí. Puedes decir: regla, y la regla; hecho, y el hecho; pregunta; meta; "
                "deduce; lee las reglas; o borra los hechos.")
    if pag.get("error"):
        return "Hay un error en las reglas. Revísalo en pantalla."
    sig, formulas, ctx = pag["atomos"].significado, pag["formulas"], pag["ctx"]
    if a == "regla":
        return f"Regla agregada. Ahora hay {len(formulas)} reglas y {len(sig)} proposiciones."
    if a == "hecho":
        return f"Hecho agregado: {post['arg']}."
    if a == "borrar_hechos":
        return "Listo, borré los hechos."
    if a == "leer_reglas":
        return "Las reglas son. " + " ".join(f"Regla {i}: {t}." for i, t in enumerate(pag["reglas_texto"], 1))
    if ctx is None:
        return "Hay un error en los hechos. Revísalo en pantalla."
    prep = preparar_reglas(reglas_para_motor(formulas, pag["reglas_texto"], ctx))
    if a == "adelante":
        return texto_voz_adelante(encadenar_adelante(prep), sig)
    try:
        lista, nuevos = analizar_existentes([post["arg"]], pag["atomos"])
    except ValueError as e:
        return f"No pude entender la frase. {e}"
    if nuevos:
        return "Esa frase no coincide con ninguna proposición de las reglas."
    meta = lista[0]
    if a == "meta":
        res = resolver_meta(prep, meta, sig, formulas + ctx["formulas"])
        return resumen_meta(res, sig, meta)[2]
    r = consultar(formulas, ctx["formulas"], meta)  # pregunta
    t = texto_nnf(_nnf(meta), sig)
    if r["estado"] == "inconsistente":
        return "Los hechos contradicen las reglas."
    if r["veredicto"] == "se_deduce":
        return f"Sí, se deduce que {t}."
    if r["veredicto"] == "se_refuta":
        return f"No. Es falso que {t}."
    return f"No se puede determinar que {t} con los datos actuales."


def vista_voz(pag):
    st.caption("Usa el reconocimiento de voz del navegador: **Chrome o Edge**, con internet y permiso de micrófono. "
               "Di por ejemplo: «regla si llueve entonces no voy a trabajar», «hecho llueve», «meta voy a trabajar», "
               "«pregunta voy a trabajar», «deduce», «lee las reglas» o «borra los hechos».")
    c1, c2 = st.columns(2)
    with c1:
        modo = st.radio("¿Qué vas a dictar?", MODOS_VOZ, key="voz_modo",
                        help="«Automático» detecta la palabra clave (regla, hecho, pregunta, meta, deduce). "
                             "Con un modo fijo no hace falta decir la palabra clave.")
    with c2:
        idioma = st.selectbox("Idioma", ["es-MX", "es-ES", "es-AR", "es-CO", "es-US", "es-CL"], key="voz_idioma")

    post = st.session_state.pop("voz_post", None)
    if post:
        texto = responder_voz(post, pag)
        st.session_state["voz_respuesta"] = {"id": int(time.time() * 1000), "texto": texto, "hablada": False}
        log = st.session_state.setdefault("voz_log", [])
        log.append((post["dicho"], texto))
        del log[:-8]
    resp = st.session_state.get("voz_respuesta")
    valor = _componente_voz()(respuesta=({"id": resp["id"], "texto": texto_para_voz(resp["texto"])} if resp else None),
                              idioma=idioma, hablar=bool(resp) and not resp["hablada"],
                              key="voz_comp", default=None)
    if resp:
        resp["hablada"] = True
    if isinstance(valor, dict) and valor.get("id") != st.session_state.get("voz_ultimo_id"):
        st.session_state["voz_ultimo_id"] = valor.get("id")
        accion, arg = interpretar_voz(valor.get("texto", ""), modo)
        st.session_state["cmd_voz"] = (accion, arg, valor.get("texto", ""))
        st.rerun()
    for dicho, respuesta in reversed(st.session_state.get("voz_log", [])):
        st.markdown(f"🗣️ **Tú:** {dicho}  \n🤖 **Sistema:** {respuesta}")


# ----------------------------------------------------------------------------
# 5. INTERFAZ STREAMLIT
# ----------------------------------------------------------------------------
SIN_EJEMPLO = "(escribir el mío)"

EJEMPLOS = {
    "Día / lluvia / trabajo": (
        "Si es de día, entonces voy a trabajar\n"
        "Si llueve, entonces no voy a trabajar\n"
        "Es de día"
    ),
    "Inconsistente": (
        "Si llueve, entonces me mojo\n"
        "Llueve\n"
        "No me mojo"
    ),
    "Todos los conectivos": (
        "Si estudio entonces apruebo\n"
        "Apruebo si y solo si no repruebo\n"
        "Estudio o juego\n"
        "No es cierto que juego y estudio"
    ),
    "Diagnóstico (enfermedades)": (
        "Si tiene gripe entonces tiene fiebre y tiene tos\n"
        "Si tiene alergia entonces tiene estornudos y no tiene fiebre\n"
        "Si tiene covid entonces tiene fiebre y pierde el olfato\n"
        "Si tiene gripe entonces no pierde el olfato\n"
        "Tiene gripe o tiene alergia o tiene covid"
    ),
    "Patrones de síntomas (16 reglas)": (
        "Si tiene fiebre y tos entonces patrón compatible con influenza\n"
        "Si tiene fiebre y dolores musculares entonces patrón compatible con influenza\n"
        "Si tiene fiebre y comienzo brusco de síntomas entonces patrón compatible con influenza\n"
        "Si tiene estornudos y congestión nasal entonces patrón compatible con resfriado común\n"
        "Si tiene dolor de garganta y congestión nasal entonces patrón compatible con resfriado común\n"
        "Si tiene tos y congestión nasal y síntomas leves entonces patrón compatible con resfriado común\n"
        "Si tiene estornudos y picazón nasal entonces patrón compatible con rinitis alérgica\n"
        "Si tiene picazón ocular y secreción nasal acuosa entonces patrón compatible con rinitis alérgica\n"
        "Si tiene fiebre y tos entonces patrón compatible con COVID-19\n"
        "Si tiene tos y pérdida reciente del olfato entonces patrón compatible con COVID-19\n"
        "Si tiene fiebre y cansancio y dolor de garganta entonces patrón compatible con COVID-19\n"
        "Si tiene tos persistente y flema entonces patrón compatible con bronquitis aguda\n"
        "Si tiene tos persistente y molestias en el pecho entonces patrón compatible con bronquitis aguda\n"
        "Si tiene dificultad para respirar entonces requiere valoración médica urgente\n"
        "Si tiene dolor persistente en el pecho entonces requiere valoración médica urgente\n"
        "Si tiene confusión nueva entonces requiere valoración médica urgente"
    ),
}


# --- callbacks ---------------------------------------------------------------
def _limpiar_consultas():
    """Al cambiar de base se vacían hechos, pregunta y meta."""
    for k in ("hechos_texto", "pregunta_txt", "meta_txt"):
        st.session_state[k] = ""
    for k in list(st.session_state.keys()):
        if str(k).startswith(("hv_", "hf_")):
            st.session_state[k] = []


def _cargar_ejemplo():
    sel = st.session_state.get("ejemplo_sel")
    if sel in EJEMPLOS:
        st.session_state["texto_reglas"] = EJEMPLOS[sel]
        st.session_state["base_id_actual"] = None
        st.session_state["nombre_base"] = ""
        _limpiar_consultas()


def _cargar_guardada():
    fila = cargar_base(st.session_state.get("base_sel"))
    if fila:
        st.session_state["texto_reglas"] = fila["reglas"]
        st.session_state["nombre_base"] = fila["nombre"]
        st.session_state["base_id_actual"] = fila["id"]
        st.session_state["ejemplo_sel"] = SIN_EJEMPLO
        _limpiar_consultas()
        st.session_state["aviso"] = f"Base «{fila['nombre']}» cargada."


def _eliminar_guardada():
    base_id = st.session_state.get("base_sel")
    fila = cargar_base(base_id)
    if fila:
        borrar_base(base_id)
        if st.session_state.get("base_id_actual") == base_id:
            st.session_state["base_id_actual"] = None
        st.session_state["aviso"] = f"Base «{fila['nombre']}» eliminada."
    st.session_state.pop("base_sel", None)
    st.session_state["confirmar_borrado"] = False


# --- vistas ------------------------------------------------------------------
MAX_HOJAS_VISTA = 24  # máximo de ramas que se dibujan cuando el tablero es demasiado grande


LIMITE_PLOTLY = 700  # a partir de aquí el gráfico interactivo es lento: se ofrece la imagen


@st.cache_resource(show_spinner=False)
def tablero_completo(formulas, max_nodos):
    """Intenta el tablero completo (se guarda en caché mientras no cambien las reglas)."""
    return Tablero(list(formulas), max_nodos=max_nodos)


def tablero_parcial(formulas, max_hojas=MAX_HOJAS_VISTA):
    """Mayor número de pasos cuyo árbol no supera `max_hojas` ramas. Devuelve (tablero, pasos)."""
    k = 0
    while True:
        t = Tablero(formulas, limite_pasos=k + 1)
        if len(t.pasos) <= k or len(t.hojas()) > max_hojas:
            break
        k += 1
    return Tablero(formulas, limite_pasos=k), k


def vista_resultado_sat(formulas, atomos):
    """Resultado de la base calculado con el motor SAT (para tableros demasiado grandes)."""
    sig = atomos.significado
    letras = list(sig)
    motor = MotorSAT(formulas)
    if motor.sat() is None:
        st.error("La base de conocimiento es **inconsistente**: ninguna asignación hace verdaderas todas las "
                 "reglas (verificado con el motor SAT).")
        return
    st.success("La base de conocimiento es **consistente** (verificado con un motor SAT exacto): existen mundos "
               "en los que todas las reglas se cumplen.")
    estado = estado_atomos(motor, letras)
    if any(e != "?" for e in estado.values()):
        st.markdown("\n\n".join(resumen_lineas(sig, estado, {}, letras)))
    ejemplos = mundos_ejemplo(motor, letras, 5)
    with st.expander(f"Ejemplos de mundos posibles ({len(ejemplos)})"):
        st.caption("Se listan solo las proposiciones verdaderas; las demás son falsas en ese ejemplo. "
                   "Hay muchos más mundos: usa la pestaña «Preguntas» para acotarlos con hechos.")
        for i, m in enumerate(ejemplos, 1):
            st.write(f"**Mundo {i}:** " + frase_verdaderas(sig, letras, m) + ".")


def vista_tablero(formulas, completo, atomos, ancho_rama, alto_nivel, max_nodos):
    st.subheader("Tablero semántico")
    grande = completo.truncado
    if grande:
        st.warning("El tablero completo supera el límite de nodos (cada «si… entonces…» o «o» sin resolver "
                   "duplica las ramas). Puedes subir el «Límite de nodos» en la barra lateral. Mientras tanto "
                   "se muestra el inicio del desarrollo; el resultado y las preguntas se resuelven con un "
                   "motor SAT exacto, sin necesidad del árbol completo.")
        _, total = tablero_parcial(formulas)
    else:
        total = len(completo.pasos)

    if total > 0:
        mostrar_pasos = st.slider("Pasos del desarrollo a mostrar", 0, total, total,
                                  help="0 = solo la base de conocimiento; el máximo es el tablero terminado "
                                       "(o el máximo que se puede dibujar).")
    else:
        mostrar_pasos = 0
    if mostrar_pasos == total and not grande:
        tablero = completo
    else:
        tablero = Tablero(formulas, limite_pasos=mostrar_pasos, max_nodos=max_nodos)

    st.caption(f"Árbol mostrado: {len(tablero.nodos)} nodos · {len(tablero.hojas())} ramas · "
               f"{len(tablero.ramas_abiertas())} abiertas")
    if len(tablero.nodos) <= LIMITE_PLOTLY:
        fig = figura_arbol(tablero, ancho_rama, alto_nivel)
        mostrar_figura(fig)
        st.download_button("Descargar árbol (HTML interactivo)",
                           fig.to_html(include_plotlyjs="cdn"), file_name="tablero.html", mime="text/html")
    else:
        st.info("El árbol es muy grande para el gráfico interactivo. Genera la imagen con el botón de abajo.")
    st.caption("✓n = fórmula ya desarrollada en el paso n · ✕ = rama cerrada (átomo y su negación) "
               "· ● = rama abierta")
    bloque_imagen(tablero, ancho_rama, alto_nivel, "tablero", atomos.significado)

    with st.expander("Ver pasos de expansión"):
        if tablero.pasos:
            st.dataframe(pd.DataFrame(tablero.pasos), hide_index=True)
        else:
            st.write("Todavía no se aplica ninguna regla.")

    st.subheader("Resultado")
    if grande:
        vista_resultado_sat(formulas, atomos)
        return
    if mostrar_pasos < total:
        st.info(f"Mostrando {mostrar_pasos} de {total} pasos. Mueve el control al máximo para ver el resultado final.")
        return

    abiertas = completo.ramas_abiertas()
    cerradas = completo.ramas_cerradas()
    letras = list(atomos.significado)
    st.write(f"Ramas cerradas: **{len(cerradas)}** · Ramas abiertas: **{len(abiertas)}**")

    if not abiertas:
        st.error("Todas las ramas se cierran: la base de conocimiento es **inconsistente** "
                 "(contradictoria). No existe ninguna asignación de valores que haga verdaderas todas las reglas.")
    else:
        st.success("La base de conocimiento es **consistente**. Condiciones en las que todas las reglas se cumplen:")
        filas = []
        for i, hoja in enumerate(abiertas, 1):
            valores = Tablero.literales(hoja)
            asign = {l: valores.get(l, False) for l in letras}
            ok = all(evaluar(f, asign) for f in formulas)
            filas.append({
                "Rama abierta": i,
                "Asignación": modelo_texto(letras, valores),
                "Se cumple cuando": frase_modelo(atomos.significado, letras, valores),
                "Verificación": "✔ todas las reglas son V" if ok else "✘ revisar",
            })
        st.dataframe(pd.DataFrame(filas), hide_index=True)
        st.caption("«libre» = el átomo no aparece en la rama: puede valer V o F sin afectar a las reglas.")

    with st.expander("Salida en texto (para copiar)"):
        st.code(informe_texto(atomos, completo), language=None)


def panel_hechos(atomos):
    """Hechos conocidos, compartidos por Preguntas y Encadenamiento. Devuelve None si hay un error."""
    sig = atomos.significado
    letras = list(sig)
    firma = "".join(letras)

    def fmt(l):
        return f"{l} · {sig[l]}"

    with st.expander("📌 Hechos conocidos (se usan en Preguntas y en el Encadenamiento)", expanded=True):
        c1, c2 = st.columns(2)
        with c1:
            sel_v = st.multiselect("Hechos VERDADEROS", letras, format_func=fmt, key=f"hv_{firma}")
        with c2:
            sel_f = st.multiselect("Hechos FALSOS", letras, format_func=fmt, key=f"hf_{firma}")
        otros = st.text_area("Otros hechos (opcional, uno por línea, escritos igual que en las reglas)",
                             key="hechos_texto", height=80)
        choque = sorted(set(sel_v) & set(sel_f))
        if choque:
            st.error("Marcaste como verdadero y falso a la vez: " + ", ".join(fmt(l) for l in choque))
            return None
        textos = separar_reglas(otros)
        try:
            extra, nuevos = analizar_existentes(textos, atomos)
        except ValueError as e:
            st.error(str(e))
            return None
        if nuevos:
            st.warning("Estos hechos no aparecen en las reglas (¿están escritos igual?): "
                       + "; ".join(f"«{n}»" for n in nuevos))
            return None
    items = ([(sig[l], ("atomo", l)) for l in sel_v]
             + [("No " + _minus(sig[l]), ("no", ("atomo", l))) for l in sel_f]
             + list(zip(textos, extra)))
    resumen = "; ".join([f"{sig[l]} (V)" for l in sel_v] + [f"{sig[l]} (F)" for l in sel_f] + textos)
    return {"items": items, "formulas": [f for _, f in items], "resumen": resumen}


def reglas_para_motor(formulas, reglas_texto, ctx):
    """Reglas R1..Rn y hechos H1..Hm como [(etiqueta, texto, fórmula)] para el encadenamiento."""
    reglas = [(f"R{i}", t, f) for i, (t, f) in enumerate(zip(reglas_texto, formulas), 1)]
    return reglas + [(f"H{j}", t, f) for j, (t, f) in enumerate(ctx["items"], 1)]


def vista_preguntas(atomos, formulas, reglas_texto, texto_reglas, ancho_rama, alto_nivel, max_nodos, ctx):
    sig = atomos.significado
    letras = list(sig)
    firma = "".join(letras)
    if ctx is None:
        st.info("Corrige primero los «Hechos conocidos» (arriba).")
        return
    hechos = ctx["formulas"]

    st.subheader("Preguntas sobre las reglas")
    st.caption("Los hechos son los de «Hechos conocidos» (arriba). Haz una **pregunta** y el sistema dice si se deduce, "
               "se descarta o queda indeterminada.")
    c3, c4 = st.columns(2)
    with c3:
        pregunta_txt = st.text_input("Pregunta (opcional): una proposición o fórmula en español",
                                     key="pregunta_txt",
                                     help="Ej.: «Tiene covid», «Tiene gripe o tiene covid», "
                                          "«Si tiene fiebre entonces tiene tos».")
    with c4:
        rapida = st.selectbox("…o elige una proposición", [""] + letras, key=f"pr_{firma}",
                              format_func=lambda l: "(ninguna)" if l == "" else f"¿{sig[l]}?")
    try:
        pregunta = None
        if pregunta_txt.strip():
            lista, nuevos = analizar_existentes([pregunta_txt], atomos)
            if nuevos:
                st.warning("Esa pregunta no coincide con ninguna proposición de las reglas: "
                           + "; ".join(f"«{n}»" for n in nuevos))
                return
            pregunta = lista[0]
        elif rapida:
            pregunta = ("atomo", rapida)
    except ValueError as e:
        st.error(str(e))
        return
    texto_preg = pregunta_txt.strip() or (sig[rapida] if rapida else "")

    r = consultar(formulas, hechos, pregunta)

    st.markdown("---")
    st.subheader("Respuesta")

    if r["estado"] == "inconsistente":
        st.error("Los hechos **contradicen las reglas**: no existe ningún mundo posible en el que todo sea "
                 "verdadero a la vez. Revisa los hechos marcados.")
        return

    veredicto = r["veredicto"]
    voz = []
    if pregunta is not None:
        etiqueta = f"«{texto_preg}»"
        if veredicto == "se_deduce":
            st.success(f"✅ **Sí, se deduce.** {etiqueta} es verdadera en todos los mundos posibles "
                       "que cumplen las reglas y los hechos.")
            voz.append(f"Sí, se deduce que {texto_preg}.")
        elif veredicto == "se_refuta":
            st.error(f"🚫 **No.** {etiqueta} es falsa en todos los mundos posibles "
                     "que cumplen las reglas y los hechos.")
            voz.append(f"No. Es falso que {texto_preg}.")
        else:
            st.info(f"❓ **No se puede determinar.** {etiqueta} es verdadera en algunos mundos y falsa en otros; "
                    "faltan hechos para decidir.")
            st.caption("Ejemplo donde es verdadera: " + frase_verdaderas(sig, letras, r["ej_verdadero"]) + ".")
            st.caption("Ejemplo donde es falsa: " + frase_verdaderas(sig, letras, r["ej_falso"]) + ".")
            voz.append(f"No se puede determinar que {texto_preg} con los datos actuales.")

    motor = r["motor"]
    estado = estado_atomos(motor, letras)
    dados = hechos_literales(hechos)
    lineas = resumen_lineas(sig, estado, dados, letras)
    st.markdown("**Con las reglas y los hechos indicados:**")
    st.markdown("\n\n".join(lineas))
    voz += lineas

    iconos = {"V": "✅ Verdadero", "F": "🚫 Falso", "?": "❓ Indeterminado"}
    st.dataframe(pd.DataFrame({
        "Letra": letras,
        "Proposición": [sig[l] for l in letras],
        "Estado": [iconos[estado[l]] + (" (dato)" if l in dados else "") for l in letras],
    }), hide_index=True)
    boton_voz(" ".join(voz))

    traza = cadena_razonamiento(sig, formulas, reglas_texto, hechos)
    if traza:
        with st.expander("Cómo se llegó a la conclusión (reglas aplicadas)", expanded=True):
            for paso in traza:
                st.markdown("- " + paso)
    ejemplos = mundos_ejemplo(motor, letras, 5)
    with st.expander(f"Ejemplos de mundos posibles compatibles ({len(ejemplos)})"):
        st.caption("Se listan solo las proposiciones verdaderas; las demás son falsas en ese ejemplo. "
                   "Puede haber muchos más mundos.")
        for i, m in enumerate(ejemplos, 1):
            st.write(f"**Mundo {i}:** " + frase_verdaderas(sig, letras, m) + ".")
    with st.expander("Ver el árbol semántico de esta consulta"):
        if pregunta is None:
            premisas_arbol = r["premisas"]
            st.caption("Árbol de las reglas + los hechos indicados.")
        elif veredicto == "se_refuta":
            premisas_arbol = r["premisas"] + [pregunta]
            st.caption("Árbol con la pregunta AFIRMADA: si todas las ramas se cierran (✕), la pregunta "
                       "contradice las reglas y los hechos, por eso es falsa.")
        else:
            premisas_arbol = r["premisas"] + [neg(pregunta)]
            st.caption("Árbol de refutación: reglas + hechos + la NEGACIÓN de la pregunta. "
                       "Si todas las ramas se cierran (✕), la pregunta se deduce; las ramas abiertas (●) "
                       "son mundos donde la pregunta es falsa.")
        t = Tablero(premisas_arbol, max_nodos=max_nodos)
        if not t.completo:
            st.info("El árbol de esta consulta supera el límite de nodos; sube el «Límite de nodos» en la barra "
                    "lateral. La respuesta de arriba sí es exacta (motor SAT).")
        else:
            if pregunta is not None:
                if not t.ramas_abiertas():
                    st.success("✅ Todas las ramas se cierran.")
                else:
                    st.info(f"Quedan {len(t.ramas_abiertas())} rama(s) abierta(s).")
            st.caption(f"{len(t.nodos)} nodos · {len(t.hojas())} ramas")
            if len(t.nodos) <= LIMITE_PLOTLY:
                mostrar_figura(figura_arbol(t, ancho_rama, alto_nivel))
            bloque_imagen(t, ancho_rama, alto_nivel, "consulta", sig)

    # --- guardar la consulta ------------------------------------------------
    base_id = st.session_state.get("base_id_actual")
    fila = cargar_base(base_id) if base_id else None
    puede = bool(fila) and fila["reglas"] == texto_reglas
    if st.button("💾 Guardar esta consulta", disabled=not puede, key="guardar_consulta"):
        guardar_consulta(base_id, ctx["resumen"], texto_preg,
                         ETIQUETA_VEREDICTO.get(veredicto, "—"), "\n".join(lineas))
        st.toast("Consulta guardada en el historial.")
    if not puede:
        st.caption("Para guardar consultas, guarda primero la base actual en la pestaña «Guardado» "
                   "(y no la modifiques después sin volver a guardarla).")


def _vista_adelante(sig, letras, prep):
    st.caption("Parte de los hechos y dispara, en orden, cada regla cuyas condiciones ya se cumplen, "
               "hasta que no se pueda concluir nada más.")
    res = encadenar_adelante(prep)
    if res["conflicto"]:
        c = res["conflicto"]
        st.error(f"⚠️ Contradicción en **{c['et']}** «{c['texto']}»: {c['motivo']}.")
    st.markdown("### Orden en que se disparan las reglas")
    if res["eventos"]:
        st.markdown("\n".join(lineas_adelante(res, sig)))
    else:
        st.info("No hay hechos todavía: agrega hechos en «Hechos conocidos» o como reglas de una sola proposición.")
    conocido = res["conocido"]
    ver = [_frase(sig, l, True) for l in letras if conocido.get(l) is True]
    fal = [_frase(sig, l, True) for l in letras if conocido.get(l) is False]
    ind = [_frase(sig, l, True) for l in letras if l not in conocido]
    st.markdown("### Conclusiones")
    if ver:
        st.success("✅ Verdadero: " + "; ".join(ver) + ".")
    if fal:
        st.warning("🚫 Falso: " + "; ".join(fal) + ".")
    if ind:
        st.info(f"❓ Sin determinar ({len(ind)}): " + "; ".join(ind) + ".")
    st.dataframe(pd.DataFrame({
        "Letra": letras, "Proposición": [sig[l] for l in letras],
        "Valor": [("V" if conocido[l] else "F") if l in conocido else "?" for l in letras]}), hide_index=True)
    if res["pendientes"]:
        with st.expander(f"Reglas que no se pudieron disparar ({len(res['pendientes'])})"):
            for p in res["pendientes"]:
                faltan = "; ".join(_frase(sig, l, True) for l, v in p["faltan"])
                st.markdown(f"- **{p['et']}** «{p['texto']}» — faltan datos sobre: {faltan}.")
    boton_voz(texto_voz_adelante(res, sig))


def _vista_atras(atomos, formulas, ctx, prep, firma):
    sig = atomos.significado
    letras = list(sig)
    st.caption("Elige una **meta**: el sistema busca reglas que la concluyan y demuestra, una por una, "
               "las submetas que esas reglas necesitan.")
    c1, c2 = st.columns(2)
    with c1:
        meta_txt = st.text_input("Meta (qué quieres demostrar)", key="meta_txt",
                                 help="Ej.: «Voy a trabajar», «No voy a trabajar», «Tiene gripe o tiene covid».")
    with c2:
        rapida = st.selectbox("…o elige una proposición", [""] + letras, key=f"mr_{firma}",
                              format_func=lambda l: "(ninguna)" if l == "" else f"¿{sig[l]}?")
    try:
        if meta_txt.strip():
            lista, nuevos = analizar_existentes([meta_txt], atomos)
            if nuevos:
                st.warning("Esa meta no coincide con ninguna proposición de las reglas: "
                           + "; ".join(f"«{n}»" for n in nuevos))
                return
            meta = lista[0]
        elif rapida:
            meta = ("atomo", rapida)
        else:
            st.info("Escribe una meta o elige una proposición.")
            return
    except ValueError as e:
        st.error(str(e))
        return
    res = resolver_meta(prep, meta, sig, formulas + ctx["formulas"])
    nivel, texto, voz = resumen_meta(res, sig, meta)
    {"ok": st.success, "error": st.error, "info": st.info}[nivel](texto)
    arbol = res["arbol_contra"] if res["veredicto"] == "refutada" else res["arbol"]
    st.markdown("### Cadena de reglas y submetas")
    st.markdown("\n".join(lineas_arbol(arbol, sig)))
    boton_voz(voz)


def vista_encadenamiento(atomos, formulas, reglas_texto, ctx):
    if ctx is None:
        st.info("Corrige primero los «Hechos conocidos» (arriba).")
        return
    sig = atomos.significado
    letras = list(sig)
    prep = preparar_reglas(reglas_para_motor(formulas, reglas_texto, ctx))
    for r in prep:
        if r["error"]:
            st.warning(f"{r['et']} «{r['texto']}»: {r['error']} (se ignora en el encadenamiento).")
    t_adelante, t_atras = st.tabs(["➡️ Hacia adelante (de los hechos a las conclusiones)",
                                   "⬅️ Hacia atrás (demostrar una meta)"])
    with t_adelante:
        _vista_adelante(sig, letras, prep)
    with t_atras:
        _vista_atras(atomos, formulas, ctx, prep, "".join(letras))


def vista_guardado(atomos, formulas, completo, texto_reglas):
    base_id = st.session_state.get("base_id_actual")

    st.subheader("Guardar la base actual")
    nombre = st.text_input("Nombre de la base", key="nombre_base", placeholder="Ej.: Diagnóstico de enfermedades")
    if st.button("💾 Guardar / actualizar", disabled=not nombre.strip()):
        nuevo_id = guardar_base(nombre.strip(), texto_reglas, resumen_resultado(atomos, formulas, completo))
        st.session_state["base_id_actual"] = nuevo_id
        st.session_state["aviso"] = f"Base «{nombre.strip()}» guardada."
        st.rerun()
    st.caption("Si ya existe una base con ese nombre, se actualiza (su historial de consultas se conserva).")

    st.subheader("Bases guardadas")
    bases = listar_bases()
    if not bases:
        st.caption("Aún no hay bases guardadas.")
    else:
        etiquetas = {b["id"]: f"{b['nombre']} · {b['actualizado']}" for b in bases}
        st.selectbox("Elige una base", list(etiquetas), format_func=lambda i: etiquetas[i], key="base_sel")
        c1, c2 = st.columns(2)
        with c1:
            st.button("📂 Cargar", on_click=_cargar_guardada)
        with c2:
            conf = st.checkbox("Confirmo que quiero eliminarla", key="confirmar_borrado")
            st.button("🗑️ Eliminar", disabled=not conf, on_click=_eliminar_guardada)

    fila = cargar_base(base_id) if base_id else None
    if fila:
        st.markdown("---")
        st.subheader(f"Historial de «{fila['nombre']}»")
        st.caption(f"Creada: {fila['creado']} · Última actualización: {fila['actualizado']}")
        if fila["reglas"] != texto_reglas:
            st.warning("Las reglas del editor son distintas a las guardadas. Guarda para actualizar la base.")
        if fila["resultado"]:
            res = json.loads(fila["resultado"])
            if not res.get("consistente"):
                st.error("Resultado guardado: base inconsistente.")
            else:
                if res.get("completo", True):
                    st.success(f"Resultado guardado: consistente · {res['ramas_abiertas']} mundo(s) posible(s) · "
                               f"{res['ramas_cerradas']} rama(s) cerrada(s).")
                else:
                    st.success("Resultado guardado: consistente (base grande; se guardan ejemplos de mundos "
                               "posibles calculados con el motor SAT).")
                st.dataframe(pd.DataFrame(res["modelos"]).rename(columns={
                    "asignacion": "Asignación", "se_cumple_cuando": "Se cumple cuando"}), hide_index=True)
        consultas = listar_consultas(fila["id"])
        st.markdown(f"**Consultas guardadas: {len(consultas)}**")
        if consultas:
            st.dataframe(pd.DataFrame([dict(c) for c in consultas]).rename(columns={
                "fecha": "Fecha", "hechos": "Hechos", "pregunta": "Pregunta",
                "veredicto": "Veredicto", "respuesta": "Respuesta"}), hide_index=True)


def _pagina():
    """Dibuja la página y devuelve lo necesario para la interfaz de voz."""
    pag = {"error": None, "atomos": None, "formulas": [], "reglas_texto": [], "ctx": None}

    with st.sidebar:
        st.header("Opciones")
        st.selectbox("Cargar ejemplo", [SIN_EJEMPLO] + list(EJEMPLOS), key="ejemplo_sel",
                     on_change=_cargar_ejemplo)
        ancho_rama = st.slider("Ancho por rama (px)", 120, 400, 190, 10)
        alto_nivel = st.slider("Alto por nivel (px)", 40, 120, 62, 2)
        max_nodos = st.slider("Límite de nodos del tablero", 500, 20000, 3000, 500,
                              help="Si el árbol completo no termina, sube este límite (puede tardar más).")
        st.markdown(
            "**Conectores reconocidos**\n\n"
            "- «y» → ∧\n- «o» → ∨\n- «no» → ¬\n- «si … entonces …» → →\n- «si y solo si» ↔\n\n"
            "También: «no es cierto que …» → ¬ de toda la oración.\n\n"
            "«Tiene fiebre y tos» se entiende como «tiene fiebre y tiene tos»."
        )
        fila_actual = cargar_base(st.session_state["base_id_actual"]) if st.session_state["base_id_actual"] else None
        st.markdown("---")
        st.caption(f"💾 Base actual: **{fila_actual['nombre']}**" if fila_actual
                   else "💾 Base actual: sin guardar")

    texto = st.text_area("Base de conocimiento (una regla por línea)", height=170, key="texto_reglas")

    reglas_texto = separar_reglas(texto)
    if not reglas_texto:
        st.info("Escribe al menos una regla.")
        pag["error"] = "No hay reglas."
        return pag

    # --- análisis -----------------------------------------------------------
    atomos = TablaAtomos()
    try:
        formulas = [analizar(r, atomos) for r in reglas_texto]
    except ValueError as e:
        st.error(str(e))
        pag["error"] = str(e)
        return pag

    col1, col2 = st.columns([1, 2])
    with col1:
        st.subheader("1. Átomos")
        st.dataframe(pd.DataFrame({"Letra": list(atomos.significado),
                                   "Significado": list(atomos.significado.values())}),
                     hide_index=True)
    with col2:
        st.subheader("2. Reglas y fórmulas")
        st.dataframe(pd.DataFrame({
            "Regla": [f"R{i + 1}" for i in range(len(formulas))],
            "Texto": reglas_texto,
            "Fórmula": [f"R{i + 1}: {a_texto(f)}" for i, f in enumerate(formulas)],
        }), hide_index=True)

    completo = tablero_completo(tuple(formulas), max_nodos)
    ctx = panel_hechos(atomos)
    pag.update(atomos=atomos, formulas=formulas, reglas_texto=reglas_texto, ctx=ctx)

    tab1, tab2, tab3, tab4 = st.tabs(["🌳 Tablero", "💬 Preguntas", "🔗 Encadenamiento", "💾 Guardado"])
    with tab1:
        vista_tablero(formulas, completo, atomos, ancho_rama, alto_nivel, max_nodos)
    with tab2:
        vista_preguntas(atomos, formulas, reglas_texto, texto, ancho_rama, alto_nivel, max_nodos, ctx)
    with tab3:
        vista_encadenamiento(atomos, formulas, reglas_texto, ctx)
    with tab4:
        vista_guardado(atomos, formulas, completo, texto)
    return pag


def main():
    st.set_page_config(page_title="Tablero semántico", page_icon="🌳", layout="wide")
    iniciar_db()
    st.session_state.setdefault("texto_reglas", EJEMPLOS["Día / lluvia / trabajo"])
    st.session_state.setdefault("base_id_actual", None)
    st.session_state.setdefault("hechos_texto", "")
    aplicar_comando_voz()  # antes de crear los widgets
    aviso = st.session_state.pop("aviso", None)
    if aviso:
        st.toast(aviso)

    st.title("🌳 Tablero semántico a partir de reglas en español")
    st.caption("Escribe una regla o hecho por línea. Se supone que **todas** son verdaderas "
               "y se buscan las condiciones en las que se cumplen.")
    slot_voz = st.expander("🎙️ Voz: dictar reglas, hechos o preguntas y escuchar la respuesta", expanded=True)
    pag = _pagina()
    with slot_voz:
        vista_voz(pag)


if __name__ == "__main__":
    main()