// Adım listesinin yoklaması (htmx, #steps) kullanıcı bir formla uğraşırken atlanır:
// açık bir "Atla" formu, #steps içinde odak ya da yazılmış bir not/gerekçe varken
// yenileme yazılanı silerdi. Odak çıkınca ve form kapanınca yoklama kaldığı yerden sürer.
document.addEventListener("htmx:beforeRequest", function (event) {
  var steps = event.detail.elt;
  if (!steps || steps.id !== "steps") {
    return;
  }
  var busy = steps.querySelector("details[open]") !== null ||
    steps.contains(document.activeElement);
  var fields = steps.querySelectorAll("input[type=text], textarea");
  for (var i = 0; !busy && i < fields.length; i++) {
    busy = fields[i].value !== "";
  }
  if (busy) {
    event.preventDefault();
  }
});
