"use strict";

// Tema do painel. Carrega no <head>, antes do corpo, para a página já aparecer
// nas cores certas. Sem este arquivo ou sem escolha salva, quem decide é o
// prefers-color-scheme, só no CSS.
(function () {
  const CHAVE = "ops-report-tema";
  const TEMAS = ["claro", "escuro"];
  const raiz = document.documentElement;
  const sistemaEscuro = window.matchMedia("(prefers-color-scheme: dark)");

  function validar(valor) {
    return TEMAS.includes(valor) ? valor : null;
  }

  // O localStorage pode estar bloqueado, vazio ou com valor de outra origem.
  function ler() {
    try {
      return validar(localStorage.getItem(CHAVE));
    } catch {
      return null;
    }
  }

  function guardar(tema) {
    try {
      localStorage.setItem(CHAVE, tema);
    } catch {
      // Sem onde guardar, a escolha vale só para esta página.
    }
  }

  function outroTema() {
    const escolhido = validar(raiz.getAttribute("data-tema"));
    const visivel = escolhido || (sistemaEscuro.matches ? "escuro" : "claro");
    return visivel === "escuro" ? "claro" : "escuro";
  }

  function rotular() {
    const botao = document.getElementById("tema");
    if (botao) {
      const rotulo = "Mudar para tema " + outroTema();
      botao.setAttribute("aria-label", rotulo);
      botao.setAttribute("title", rotulo);
    }
  }

  function aplicar(tema) {
    if (tema === null) {
      raiz.removeAttribute("data-tema");
    } else {
      raiz.setAttribute("data-tema", tema);
    }
    rotular();
  }

  aplicar(ler());

  document.addEventListener("DOMContentLoaded", function () {
    const botao = document.getElementById("tema");
    if (!botao) {
      return;
    }
    rotular();
    botao.hidden = false;
    botao.addEventListener("click", function () {
      const tema = outroTema();
      guardar(tema);
      aplicar(tema);
    });
  });

  // O sistema trocou de tema: as cores mudam no CSS, aqui só o rótulo.
  sistemaEscuro.addEventListener("change", rotular);

  // Voltar pelo histórico pode trazer a página pronta, com o tema antigo.
  window.addEventListener("pageshow", function (evento) {
    if (evento.persisted) {
      aplicar(ler());
    }
  });

  // Outra aba trocou o tema.
  window.addEventListener("storage", function (evento) {
    if (evento.key === CHAVE) {
      aplicar(validar(evento.newValue));
    }
  });
})();
