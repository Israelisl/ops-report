"use strict";

// Tema do painel. Carrega no <head>, antes do corpo, para a página já aparecer
// nas cores certas. Sem este arquivo, vale o tema do sistema.
(function () {
  const CHAVE = "ops-report-tema";
  const SISTEMA = "sistema";
  const TEMAS = ["claro", "escuro", SISTEMA];
  const raiz = document.documentElement;

  function validar(valor) {
    return TEMAS.includes(valor) ? valor : SISTEMA;
  }

  // O localStorage pode estar bloqueado, vazio ou com valor de outra origem.
  function ler() {
    try {
      return validar(localStorage.getItem(CHAVE));
    } catch {
      return SISTEMA;
    }
  }

  function guardar(tema) {
    try {
      localStorage.setItem(CHAVE, tema);
    } catch {
      // Sem onde guardar, a escolha vale só para esta página.
    }
  }

  function aplicar(tema) {
    if (tema === SISTEMA) {
      raiz.removeAttribute("data-tema");
    } else {
      raiz.setAttribute("data-tema", tema);
    }
    for (const botao of document.querySelectorAll("[data-opcao-tema]")) {
      const atual = validar(botao.getAttribute("data-opcao-tema")) === tema;
      botao.setAttribute("aria-pressed", String(atual));
    }
  }

  aplicar(ler());

  document.addEventListener("DOMContentLoaded", function () {
    const grupo = document.getElementById("tema");
    if (!grupo) {
      return;
    }
    aplicar(ler());
    grupo.hidden = false;
    grupo.addEventListener("click", function (evento) {
      const botao = evento.target.closest("[data-opcao-tema]");
      if (botao) {
        const tema = validar(botao.getAttribute("data-opcao-tema"));
        guardar(tema);
        aplicar(tema);
      }
    });
  });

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
