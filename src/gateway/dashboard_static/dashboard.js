/* Dashboard map. Notes come from SQLite. Tracks are the in-memory trail. */
(function () {
  var trailSeconds = 3600;
  var lastData = null;
  var map = null;
  var fitted = false;
  var basemapApplied = null;
  var remoteFailed = false;

  var STATUS = {
    pending: "En cola",
    sending: "Enviando",
    sent: "Publicada",
    failed: "Fallida",
  };

  function emptyCollection() {
    return { type: "FeatureCollection", features: [] };
  }

  function emptyStyle() {
    return {
      version: 8,
      sources: {},
      layers: [{ id: "bg", type: "background", paint: { "background-color": "#e6e0d2" } }],
    };
  }

  function localStyle(archiveUrl) {
    return {
      version: 8,
      sources: {
        omt: {
          type: "vector",
          url: "pmtiles://" + archiveUrl,
          attribution: "© OpenMapTiles © OpenStreetMap",
        },
      },
      layers: [
        { id: "bg", type: "background", paint: { "background-color": "#efe8d8" } },
        {
          id: "landcover",
          type: "fill",
          source: "omt",
          "source-layer": "landcover",
          paint: { "fill-color": "#d5e6c8", "fill-opacity": 0.7 },
        },
        {
          id: "landuse",
          type: "fill",
          source: "omt",
          "source-layer": "landuse",
          paint: { "fill-color": "#e6e0d4", "fill-opacity": 0.55 },
        },
        {
          id: "park",
          type: "fill",
          source: "omt",
          "source-layer": "park",
          paint: { "fill-color": "#c5ddb0", "fill-opacity": 0.85 },
        },
        {
          id: "water",
          type: "fill",
          source: "omt",
          "source-layer": "water",
          paint: { "fill-color": "#a3cce3" },
        },
        {
          id: "waterway",
          type: "line",
          source: "omt",
          "source-layer": "waterway",
          paint: { "line-color": "#7eb0cc", "line-width": 1.2 },
        },
        {
          id: "building",
          type: "fill",
          source: "omt",
          "source-layer": "building",
          minzoom: 13,
          paint: { "fill-color": "#d2c8b8", "fill-opacity": 0.9 },
        },
        {
          id: "roads",
          type: "line",
          source: "omt",
          "source-layer": "transportation",
          filter: ["!", ["in", ["get", "class"], ["literal", ["path", "track", "pedestrian"]]]],
          paint: {
            "line-color": "#8d8274",
            "line-width": ["interpolate", ["linear"], ["zoom"], 10, 0.4, 14, 1.6, 16, 3],
          },
        },
        {
          id: "paths",
          type: "line",
          source: "omt",
          "source-layer": "transportation",
          filter: ["in", ["get", "class"], ["literal", ["path", "track", "pedestrian", "service"]]],
          paint: { "line-color": "#b08968", "line-dasharray": [2, 1.4], "line-width": 1.3 },
        },
      ],
    };
  }

  function addOverlays() {
    if (!map || !map.isStyleLoaded() || map.getSource("notes")) {
      return;
    }
    map.addSource("notes", { type: "geojson", data: emptyCollection() });
    map.addSource("trails", { type: "geojson", data: emptyCollection() });
    map.addSource("jumps", { type: "geojson", data: emptyCollection() });
    map.addSource("latest", { type: "geojson", data: emptyCollection() });
    map.addSource("precision", { type: "geojson", data: emptyCollection() });
    map.addLayer({
      id: "precision",
      type: "circle",
      source: "precision",
      paint: {
        "circle-color": "#1f6b4a",
        "circle-opacity": 0.18,
        "circle-radius": [
          "interpolate",
          ["exponential", 2],
          ["zoom"],
          10,
          ["/", ["coalesce", ["get", "precision_m"], 0], 30],
          14,
          ["/", ["coalesce", ["get", "precision_m"], 0], 4],
          17,
          ["*", ["coalesce", ["get", "precision_m"], 0], 0.8],
        ],
      },
    });
    map.addLayer({
      id: "trails",
      type: "line",
      source: "trails",
      paint: { "line-color": "#3d5a4c", "line-width": 2, "line-opacity": 0.75 },
    });
    map.addLayer({
      id: "jump-lines",
      type: "line",
      source: "jumps",
      paint: { "line-color": "#a32020", "line-width": 2.5, "line-dasharray": [2, 1] },
    });
    map.addLayer({
      id: "latest",
      type: "circle",
      source: "latest",
      paint: {
        "circle-radius": 8,
        "circle-color": "#1f6b4a",
        "circle-opacity": ["get", "opacity"],
        "circle-stroke-width": 1,
        "circle-stroke-color": "#143d2b",
      },
    });
    map.addLayer({
      id: "note-points",
      type: "circle",
      source: "notes",
      paint: {
        "circle-radius": 7,
        "circle-color": "#14375a",
        "circle-opacity": 1,
        "circle-stroke-width": 2,
        "circle-stroke-color": "#ffffff",
      },
    });
    map.on("click", "note-points", onNoteClick);
    map.on("click", "latest", onLatestClick);
    map.on("mouseenter", "note-points", function () {
      map.getCanvas().style.cursor = "pointer";
    });
    map.on("mouseleave", "note-points", function () {
      map.getCanvas().style.cursor = "";
    });
    map.on("mouseenter", "latest", function () {
      map.getCanvas().style.cursor = "pointer";
    });
    map.on("mouseleave", "latest", function () {
      map.getCanvas().style.cursor = "";
    });
  }

  function popup(lngLat, fill) {
    var root = document.createElement("div");
    fill(root);
    new maplibregl.Popup().setLngLat(lngLat).setDOMContent(root).addTo(map);
  }

  function line(parent, text) {
    var p = document.createElement("p");
    p.textContent = text;
    parent.appendChild(p);
  }

  function onNoteClick(event) {
    var props = event.features[0].properties;
    popup(event.lngLat, function (root) {
      line(root, props.queue_id + " · " + (STATUS[props.status] || props.status));
      line(root, props.alias ? "Equipo: " + props.alias : "Nodo: " + props.node_id);
      line(root, props.text || "");
      if (props.url) {
        var a = document.createElement("a");
        a.href = props.url;
        a.textContent = props.url;
        root.appendChild(a);
      }
    });
  }

  function onLatestClick(event) {
    var props = event.features[0].properties;
    popup(event.lngLat, function (root) {
      line(root, props.alias ? props.alias + " (" + props.node_id + ")" : props.node_id);
      line(root, "Última posición: " + ageText(Number(props.age_s)));
      if (props.precision_m) {
        line(root, "Precisión reportada: " + Math.round(Number(props.precision_m)) + " m");
      }
      if (props.jump === true || props.jump === "true") {
        line(root, "Salto: este punto está a 500 m o más del anterior, en menos de 2 min.");
      }
    });
  }

  function ageText(seconds) {
    if (!isFinite(seconds) || seconds < 0) {
      return "ahora";
    }
    if (seconds < 60) {
      return "hace " + Math.round(seconds) + " s";
    }
    if (seconds < 3600) {
      return "hace " + Math.floor(seconds / 60) + " min";
    }
    return "hace " + Math.floor(seconds / 3600) + " h";
  }

  function opacityFor(ageSeconds) {
    if (ageSeconds < 120) {
      return 0.9;
    }
    if (ageSeconds < 3600) {
      return 0.5;
    }
    return 0.28;
  }

  function visiblePoints(points, now) {
    return points.filter(function (point) {
      return now - point.received_at <= trailSeconds;
    });
  }

  function draw(data) {
    if (!map || !map.getSource("notes")) {
      return;
    }
    var now = Date.now() / 1000;
    var notes = emptyCollection();
    var trails = emptyCollection();
    var jumps = emptyCollection();
    var latest = emptyCollection();
    var precision = emptyCollection();
    var bounds = [];

    data.notes.forEach(function (note) {
      if (typeof note.lat !== "number" || typeof note.lon !== "number") {
        return;
      }
      notes.features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: [note.lon, note.lat] },
        properties: {
          queue_id: note.queue_id,
          status: note.status,
          alias: note.alias,
          node_id: note.node_id,
          text: note.text,
          url: note.url,
        },
      });
      bounds.push([note.lon, note.lat]);
    });

    data.trails.forEach(function (trail) {
      var points = visiblePoints(trail.points || [], now);
      var lineCoords = [];
      points.forEach(function (point, index) {
        var coord = [point.lon, point.lat];
        bounds.push(coord);
        if (index > 0) {
          var gap = point.received_at - points[index - 1].received_at;
          if (point.jump) {
            if (lineCoords.length >= 2) {
              trails.features.push(lineFeature(lineCoords));
            }
            jumps.features.push(lineFeature([points[index - 1], point].map(asCoord)));
            lineCoords = [coord];
            return;
          }
          if (gap > 900) {
            if (lineCoords.length >= 2) {
              trails.features.push(lineFeature(lineCoords));
            }
            lineCoords = [coord];
            return;
          }
        }
        lineCoords.push(coord);
      });
      if (lineCoords.length >= 2) {
        trails.features.push(lineFeature(lineCoords));
      }
      if (points.length) {
        var last = points[points.length - 1];
        var age = now - last.received_at;
        latest.features.push({
          type: "Feature",
          geometry: { type: "Point", coordinates: [last.lon, last.lat] },
          properties: {
            node_id: trail.node_id,
            alias: trail.alias || "",
            age_s: age,
            opacity: opacityFor(age),
            precision_m: last.precision_m || 0,
            jump: !!last.jump,
          },
        });
        if (last.precision_m) {
          precision.features.push({
            type: "Feature",
            geometry: { type: "Point", coordinates: [last.lon, last.lat] },
            properties: { precision_m: last.precision_m },
          });
        }
      }
    });

    map.getSource("notes").setData(notes);
    map.getSource("trails").setData(trails);
    map.getSource("jumps").setData(jumps);
    map.getSource("latest").setData(latest);
    map.getSource("precision").setData(precision);

    if (!fitted && bounds.length) {
      fitted = true;
      var first = bounds[0];
      var box = [first[0], first[1], first[0], first[1]];
      bounds.forEach(function (coord) {
        box[0] = Math.min(box[0], coord[0]);
        box[1] = Math.min(box[1], coord[1]);
        box[2] = Math.max(box[2], coord[0]);
        box[3] = Math.max(box[3], coord[1]);
      });
      map.fitBounds(
        [
          [box[0], box[1]],
          [box[2], box[3]],
        ],
        { padding: 40, maxZoom: 16, duration: 0 }
      );
    }
  }

  function asCoord(point) {
    return [point.lon, point.lat];
  }

  function lineFeature(coordinates) {
    return {
      type: "Feature",
      geometry: { type: "LineString", coordinates: coordinates },
      properties: {},
    };
  }

  function cell(text) {
    var td = document.createElement("td");
    td.textContent = text;
    return td;
  }

  function paintTable(data) {
    var body = document.getElementById("notes");
    body.textContent = "";
    var notes = data.notes.slice(0, 50);
    if (!notes.length) {
      var empty = document.createElement("tr");
      var td = document.createElement("td");
      td.colSpan = 7;
      td.textContent = "No hay notas.";
      empty.appendChild(td);
      body.appendChild(empty);
      return;
    }
    notes.forEach(function (note) {
      var row = document.createElement("tr");
      row.appendChild(cell(note.queue_id));
      row.appendChild(cell(note.created_at));
      row.appendChild(cell(STATUS[note.status] || note.status));
      row.appendChild(cell(note.alias || "—"));
      row.appendChild(cell(note.node_id));
      row.appendChild(cell(note.text));
      var linkCell = document.createElement("td");
      if (note.url) {
        var a = document.createElement("a");
        a.href = note.url;
        a.textContent = note.url;
        linkCell.appendChild(a);
      } else {
        linkCell.textContent = "—";
      }
      row.appendChild(linkCell);
      body.appendChild(row);
    });
  }

  function paintGatewayChannel(data) {
    var box = document.getElementById("gateway-channel");
    if (!box) {
      return;
    }
    var message = (data.gateway_channel || "").trim();
    if (!message) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    box.hidden = false;
    box.textContent = message;
  }

  function paintField(data) {
    var box = document.getElementById("field-usb");
    if (!box) {
      return;
    }
    var devices = data.field_usb || [];
    box.textContent = "";
    if (!devices.length) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    devices.forEach(function (device) {
      var card = document.createElement("section");
      card.className = "field-card";
      var text = document.createElement("p");
      text.textContent = device.message || "";
      card.appendChild(text);
      if (device.can_apply && device.port) {
        var button = document.createElement("button");
        button.type = "button";
        button.textContent = device.status === "error" ? "Reintentar" : "Configurar";
        button.addEventListener("click", function () {
          button.disabled = true;
          fetch("/api/field-node", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ port: device.port }),
          }).finally(function () {
            refresh();
          });
        });
        card.appendChild(button);
      }
      box.appendChild(card);
    });
  }

  function paintSummary(data) {
    var net = document.getElementById("net");
    net.className = data.internet_ok ? "ok" : "bad";
    net.textContent = data.internet_ok
      ? "Internet: conectado a OpenStreetMap"
      : "Internet: sin conexión. Las notas nuevas se encolan.";
    var stats = data.stats;
    document.getElementById("stats").textContent =
      "En cola: " +
      stats.pending +
      " · Publicadas: " +
      stats.sent +
      " · Fallidas: " +
      stats.failed +
      " · Hoy: " +
      stats.created_today +
      " creadas / " +
      stats.sent_today +
      " enviadas";
  }

  function useEmptyBasemap() {
    remoteFailed = true;
    basemapApplied = "none";
    map.setStyle(emptyStyle());
    map.once("style.load", function () {
      addOverlays();
      if (lastData) {
        draw(lastData);
      }
    });
  }

  function scheduleRemoteFallback() {
    window.setTimeout(function () {
      if (remoteFailed || basemapApplied !== "openfreemap" || !map || map.isStyleLoaded()) {
        return;
      }
      useEmptyBasemap();
    }, 8000);
  }

  function ensureMap(kind) {
    if (typeof maplibregl === "undefined") {
      return;
    }
    if (kind === "openfreemap" && remoteFailed) {
      kind = "none";
    }
    if (basemapApplied === kind && map) {
      return;
    }
    var style;
    if (kind === "pmtiles") {
      if (typeof pmtiles !== "undefined" && !window.__pmtilesProtocol) {
        window.__pmtilesProtocol = new pmtiles.Protocol();
        maplibregl.addProtocol("pmtiles", window.__pmtilesProtocol.tile);
      }
      style = localStyle(window.location.origin + "/maps/area.pmtiles");
    } else if (kind === "openfreemap") {
      style = "https://tiles.openfreemap.org/styles/liberty";
    } else {
      style = emptyStyle();
    }
    basemapApplied = kind;
    if (!map) {
      map = new maplibregl.Map({
        container: "map",
        style: style,
        center: [0, 15],
        zoom: 1.5,
      });
      map.addControl(new maplibregl.NavigationControl(), "top-right");
      map.on("load", function () {
        addOverlays();
        if (lastData) {
          draw(lastData);
        }
      });
      scheduleRemoteFallback();
      return;
    }
    map.setStyle(style);
    map.once("style.load", function () {
      addOverlays();
      if (lastData) {
        draw(lastData);
      }
    });
    scheduleRemoteFallback();
  }

  function refresh() {
    fetch("/api/live")
      .then(function (response) {
        return response.json();
      })
      .then(function (data) {
        lastData = data;
        paintSummary(data);
        paintGatewayChannel(data);
        paintField(data);
        paintTable(data);
        ensureMap(data.basemap);
        draw(data);
      })
      .catch(function () {});
  }

  document.getElementById("win-1h").addEventListener("click", function () {
    trailSeconds = 3600;
    document.getElementById("win-1h").className = "on";
    document.getElementById("win-6h").className = "";
    if (lastData) {
      draw(lastData);
    }
  });
  document.getElementById("win-6h").addEventListener("click", function () {
    trailSeconds = 6 * 3600;
    document.getElementById("win-6h").className = "on";
    document.getElementById("win-1h").className = "";
    if (lastData) {
      draw(lastData);
    }
  });

  refresh();
  setInterval(refresh, 5000);
})();
