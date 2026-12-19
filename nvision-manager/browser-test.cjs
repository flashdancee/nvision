// Optional end-to-end test with Playwright, system Chromium and synthetic MP4.
const {chromium} = require("playwright");
const {spawn, execFileSync} = require("node:child_process");
const {mkdtempSync, readFileSync, rmSync} = require("node:fs");
const {once} = require("node:events");
const {createHash} = require("node:crypto");
const {join} = require("node:path");
const assert = require("node:assert/strict");

async function run() {
  const dataDir = mkdtempSync(join(__dirname, "browser-test-"));
  const manager = spawn("python3", [join(__dirname, "manager.py"), "--data", dataDir, "serve", "--port", "0"],
                        {stdio:["ignore","pipe","inherit"]});
  let browser;
  try {
    const [line] = await once(manager.stdout,"data");
    const origin = new URL(line.toString().trim().split(" ").at(-1)).origin;
    browser = await chromium.launch({executablePath:process.env.CHROMIUM || "/usr/bin/chromium",
      args:["--disable-background-networking","--disable-component-update","--disable-sync"]});
    const page = await browser.newPage({viewport:{width:1586,height:992}});
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror",err => errors.push(err.message));
    page.on("console",msg => { if (msg.type() === "error") console.error(msg.text()); });
    await page.route("**/*",route => route.request().url().startsWith(origin+"/") ? route.continue() : route.abort());
    const shot = async name => {
      if (process.env.SCREENSHOTS) await page.screenshot({path:join(__dirname, ".check-" + name + ".png"),fullPage:true});
    };
    await page.goto(origin);
    await shot("login");
    await page.fill("#key", readFileSync(join(dataDir,"operator.key"),"utf8").trim());
    await page.click("#loginForm button");
    await page.click("#first");
    await page.fill("#newName","West Annex");
    await page.click("#confirm");
    await page.waitForSelector("#code");
    const code = await page.inputValue("#code");
    await page.click("#cancel");
    const claim = await fetch(origin+"/v1/claim", {method:"POST",headers:{"Content-Type":"application/json"},
                                                  body:JSON.stringify({code})});
    const {token} = await claim.json();
    const auth = {Authorization:"Bearer " + token};
    const names = ["main_gate","office_entry","loading_bay","parking","warehouse","perimeter"];
    const now = Date.now();
    const cameras = names.map((id,i)=>({
      id, state:"recording", queued_clips:i===1?3:0, queued_bytes:i===1?1500000:0,
      dropped_clips:0,last_capture_ms:now
    }));
    async function beat() {
      assert.equal((await fetch(origin+"/v1/heartbeat",{method:"POST",headers:{...auth,"Content-Type":"application/json"},
                                                       body:JSON.stringify({cameras})})).status,200);
    }
    await beat();
    const media = [];
    for (const [i,name] of names.entries()) {
      const path = join(dataDir,name+".mp4");
      const scene = join(__dirname,"../nvision-connect/demo-scenes.png");
      const codec = i===1 ? ["libx265","-x265-params","pools=none:log-level=error"] : ["libx264"];
      execFileSync("ffmpeg",["-v","error","-loop","1","-framerate","3","-i",scene,"-t","4",
         "-vf", "crop=600:336:"+((i%2)*768+84)+":"+(Math.floor(i/2)*342+2),
         "-pix_fmt","yuv420p","-c:v",...codec,"-crf","17","-g","6","-threads","2",path]);
      const body = readFileSync(path);
      media.push(body);
      const sha = createHash("sha256").update(body).digest("hex");
      for (const offset of i===0 ? [4,8,12,35,39,43,47] : [4]) {
        const upload = await fetch(origin+"/v1/segments/"+name+"/"+(now-offset*1000)+"/"+sha,{
          method:"PUT",headers:{...auth,"Content-Type":"video/mp4","X-Duration-Ms":"4000"},body
        });
        assert.equal(upload.status,201);
      }
    }
    await page.click("#manageBtn");
    await page.click("#reload");
    await page.click("#wallBtn");
    await page.waitForFunction(()=>[...document.querySelectorAll(".feed img")].filter(img=>img.naturalWidth).length===6);
    const primary = await page.locator(".feed").first().boundingBox();
    const secondary = await page.locator(".feed").nth(1).boundingBox();
    assert(primary.width>secondary.width*1.9);
    await shot("desktop");
    await page.click("#layoutBtn");
    assert((await page.locator(".feed").first().boundingBox()).width < primary.width);
    await page.click("#layoutBtn");
    await page.setViewportSize({width:390,height:860});
    await page.mouse.move(0,0);
    await shot("mobile");
    await page.setViewportSize({width:1440,height:900});
    cameras[5].state = "offline";
    cameras[5].dropped_clips = 2;
    await beat();
    await page.click("#manageBtn");
    await page.click("#reload");
    await page.waitForSelector("#cameras .offline");
    await shot("health");
    cameras[5].state = "recording";
    cameras[5].dropped_clips = 0;
    await beat();
    await page.click("#reload");
    await page.waitForSelector("#cameras .offline",{state:"hidden"});
    await page.click("#wallBtn");
    await page.locator(".feed").first().click();
    await page.waitForFunction(() => document.querySelector("video").currentTime > 0);
    await page.locator("video").evaluate(v=>v.pause());
    assert.equal(await page.locator("#clips .gap").count(),1);
    await shot("archive");
    await page.fill("#until","2020-01-01T00:00");
    await page.click("#search button:first-of-type");
    await page.waitForSelector("#latest");
    assert.equal(await page.locator("#clips button").count(),0);
    await page.click("#latest");
    await page.waitForSelector("#clips button");
    assert.equal(await page.locator("#clips button").count(),7);
    await page.locator("#clips button").first().click();
    await page.waitForFunction(() => document.querySelector("video").currentTime > 0);
    await page.locator("video").evaluate(v=>v.pause());
    for (const width of [1024,768,390,320]) {
      await page.setViewportSize({width,height:860});
      await shot(String(width));
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth), "overflow at "+width);
    }
    await page.setViewportSize({width:1360,height:900});
    await page.click("#wallBtn");
    await page.locator(".feed").nth(1).click();
    assert.match(await page.locator(".feed").first().textContent(),/Office entry/);
    await page.click("#archiveBtn");
    await page.locator("#clips button").first().click();
    await page.waitForFunction(()=>document.querySelector("video").currentTime>0);
    const caption = await page.locator("#caption").textContent();
    console.log("HEVC playback used",caption.includes("H.264 preview") ? "compatibility conversion" : "native decoding");
    await page.click("#wallBtn");
    // Simulate a browser incapable of decoding the original HEVC track.
    await page.evaluate(()=>{
      const play = HTMLMediaElement.prototype.play;
      HTMLMediaElement.prototype.play = function() {
        HTMLMediaElement.prototype.play = play;
        return Promise.reject(new DOMException("Unsupported HEVC","NotSupportedError"));
      };
    });
    await page.click("#archiveBtn");
    await page.locator("#clips button").first().click();
    await page.waitForFunction(()=>document.querySelector("video").currentTime>0 &&
      document.querySelector("#caption").textContent.includes("H.264 preview"));
    const download = page.waitForEvent("download");
    await page.click("#saveBtn");
    assert.deepEqual(readFileSync(await (await download).path()),media[1]);
    await page.click("#manageBtn");
    await page.click("#add");
    await page.fill("#newName","Second site");
    await page.click("#confirm");
    await page.waitForSelector("#code");
    await page.click("#cancel");
    await page.waitForSelector("#archive",{state:"hidden"});
    assert.equal(await page.locator("#video").getAttribute("src"),null);
    await page.getByRole("button",{name:"West Annex"}).click();
    await page.waitForSelector("#wall");
    await page.click("#manageBtn");
    await page.click("#revoke");
    await page.click("#confirm");
    await page.waitForSelector("#state .revoked");
    await page.click("#pair");
    await page.click("#confirm");
    await page.waitForSelector("#code");
    assert.notEqual(await page.inputValue("#code"), code);
    await page.click("#cancel");
    await page.click("#logout");
    await page.waitForSelector("#login");
    assert.equal(await page.inputValue("#key"),"");
    assert.deepEqual(errors,[]);
    console.log("Browser sign-in, claim, camera status, playback, responsive widths, site switch, revoke, reissue and lock passed.");
  } finally {
    if (browser) await browser.close();
    if (manager.exitCode===null) { manager.kill(); await once(manager,"exit"); }
    rmSync(dataDir,{recursive:true,force:true});
  }
}
run().catch(error=>{console.error(error);process.exitCode=1;});
